"""SENTINEL demo server (laptop).

Serves static/vr.html and static/world.html over HTTPS on port 8443 and
bridges the VR page's controller messages to the STM32.

    python server.py COM5   -> real STM32 Nucleo on that serial port
    python server.py        -> no STM32: the firmware logic is simulated here
"""
import asyncio, json, math, ssl, struct, sys, time
from pathlib import Path
from aiohttp import web

HERE = Path(__file__).parent
STATIC = (HERE / "static").resolve()
PORT = sys.argv[1] if len(sys.argv) > 1 else None
state = {"thr": 1500, "str": 1500, "speed": 0, "batt": 0.0, "flags": 0, "age": 99.0}
clients, ser, last_rx = set(), None, 0.0
sim = {"thr": 1500, "str": 1500, "last": 0.0, "stop": 1, "limit": 40}
# The virtual UGV's pose lives here, so every open page (laptop, phone) shows the same UGV.
# v is its speed along its heading in m/s (negative = reversing).
pose = {"x": 0.0, "z": 0.0, "th": math.pi, "v": 0.0}
blockers = []          # collision circles [x, z, r], sent by the first page that connects
UGV_R = 0.9            # UGV collision radius (m)
driver = None          # the page currently driving; other pages only watch

# Virtual drivetrain. Full stick (the STM32's limited throttle, 40 % by default) = VMAX.
VMAX = 10.0            # top speed forward, m/s
VMAX_REV = 4.0         # top speed in reverse, m/s
ACCEL = 3.0            # m/s^2 from standstill; fades out as the UGV nears top speed
BRAKE = 7.0            # m/s^2 when the stick is pulled against the direction of travel, or on stop/failsafe
COAST = 1.5            # m/s^2 when the stick is eased off (rolling resistance and engine braking)


def crc8(data):
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0xD5) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def sim_command(ptype, payload):
    if ptype == 0x03:
        sim["thr"], sim["str"] = struct.unpack("<HH", payload)
        sim["last"] = time.time()
    elif ptype == 0x02:
        cid, val = payload
        if cid == 1:
            sim["stop"] = val
        elif cid == 2 and val <= 100:
            sim["limit"] = val


def send(ptype, payload):
    if ser:
        body = bytes([ptype, len(payload)]) + payload
        ser.write(b"\xAA" + body + bytes([crc8(body)]))
    else:
        sim_command(ptype, payload)


def us(v):  # -1..1 -> 1000..2000 us
    return int(1500 + max(-1.0, min(1.0, v)) * 500)


def clamp_us(v):
    return max(1000, min(2000, v))


async def sim_task():
    """Same logic as the STM32 firmware: arbiter, 40 % limit, 1 s failsafe."""
    while True:
        active = (time.time() - sim["last"]) < 1.0 and not sim["stop"]
        thr = 1500 + (clamp_us(sim["thr"]) - 1500) * sim["limit"] // 100 if active else 1500
        st = clamp_us(sim["str"]) if active else 1500
        flags = 0x01 | (0 if sim["stop"] else 0x02) | (0x08 if active else 0) | 0x10
        state.update(batt=11.1, thr=thr, str=st, speed=(thr - 1500) * 2 // 5, flags=flags, age=0.0)
        await asyncio.sleep(0.05)


async def serial_reader():
    global last_rx
    buf = bytearray()
    while True:
        await asyncio.sleep(0.01)
        buf += ser.read(ser.in_waiting or 1)
        while len(buf) >= 4:
            if buf[0] != 0xAA:
                del buf[0]
                continue
            n = buf[2]
            if len(buf) < n + 4:
                break
            frame = bytes(buf[:n + 4])
            del buf[:n + 4]
            if frame[1] != 0x01 or n != 9 or crc8(frame[1:3 + n]) != frame[3 + n]:
                continue
            batt, thr, st, speed, flags = struct.unpack("<HHHhB", frame[3:12])
            state.update(batt=batt / 1000, thr=thr, str=st, speed=speed, flags=flags)
            last_rx = time.time()
        state["age"] = round(time.time() - last_rx, 2) if last_rx else 99.0


def approach(v, target, rate, dt):
    """Move v towards target by at most rate * dt."""
    return min(v + rate * dt, target) if v < target else max(v - rate * dt, target)


def blocked(nx, nz):
    """True if moving to (nx, nz) runs into a blocker. Moving away from one you already
    overlap is allowed, so the UGV can never get stuck inside a collision circle."""
    for bx, bz, br in blockers:
        lim = br + UGV_R
        dn = math.hypot(nx - bx, nz - bz)
        if dn < lim and dn < math.hypot(pose["x"] - bx, pose["z"] - bz):
            return True
    return False


async def physics_task():
    last = time.time()
    while True:
        await asyncio.sleep(0.02)
        now = time.time()
        dt, last = min(now - last, 0.1), now
        active = state["age"] < 1 and (state["flags"] & 0x08)
        # stick position as a fraction of the (speed-limited) throttle the STM32 lets through
        limit = max(1, sim["limit"])
        frac = max(-1.0, min(1.0, (state["thr"] - 1500) / (5.0 * limit))) if active else 0.0
        steer = (state["str"] - 1500) / 500 if active else 0.0
        v = pose["v"]
        target = frac * (VMAX if frac >= 0 else VMAX_REV)
        if not active or v * target < 0:
            v = approach(v, 0.0, BRAKE, dt)                       # stop / failsafe, or braking
        elif abs(target) > abs(v):
            top = VMAX if target > 0 else VMAX_REV
            v = approach(v, target, ACCEL * max(0.08, 1 - (abs(v) / top) ** 2), dt)   # speeds up, slower near the top
        else:
            v = approach(v, target, COAST, dt)                    # stick eased off: rolls down
        # steering gets gentler at speed, like a real car (no 1 g turns at 10 m/s)
        pose["th"] -= steer * 1.2 / (1 + abs(v) / 6) * dt
        nx = max(-150.0, min(150.0, pose["x"] - math.sin(pose["th"]) * v * dt))
        nz = max(-150.0, min(150.0, pose["z"] - math.cos(pose["th"]) * v * dt))
        if blocked(nx, nz):
            v = 0.0                                               # hit something: stop dead
        else:
            pose["x"], pose["z"] = nx, nz
        pose["v"] = v


async def push_task():
    while True:
        msg = json.dumps({**state, "x": round(pose["x"], 3), "z": round(pose["z"], 3), "th": round(pose["th"], 4), "v": round(pose["v"], 3)})
        for ws in list(clients):
            try:
                await ws.send_str(msg)
            except Exception:
                clients.discard(ws)
        await asyncio.sleep(0.05)


async def ws_handler(request):
    global driver
    ws = web.WebSocketResponse(heartbeat=2.0)
    await ws.prepare(request)
    clients.add(ws)
    try:
        async for m in ws:
            if m.type != web.WSMsgType.TEXT:
                continue
            c = json.loads(m.data)  # MANUAL_CONTROL fields: x = forward, r = turn, -1000..1000
            if "world" in c and not blockers:
                blockers.extend(c["world"])
            if "arm" in c:
                send(0x02, bytes([1, 0 if c["arm"] else 1]))
            if "x" in c:
                # one driver at a time: any page that moves a stick or key takes over
                if c["x"] or c["r"] or driver is None:
                    driver = ws
                if driver is ws:
                    send(0x03, struct.pack("<HH", us(c["x"] / 1000), us(c["r"] / 1000)))
    finally:
        clients.discard(ws)
        if driver is ws:
            driver = None
            send(0x02, bytes([1, 1]))  # the driving page closed -> stop request
    return ws


async def page(request):
    f = (STATIC / request.match_info.get("name", "world.html")).resolve()
    if f.parent != STATIC or not f.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(f)


async def main():
    global ser
    tasks = [push_task(), physics_task()]
    if PORT:
        import serial
        ser = serial.Serial(PORT, 115200, timeout=0)
        await asyncio.sleep(0.3)
        send(0x02, bytes([2, 40]))  # 4G speed limit 40 %
        tasks.append(serial_reader())
        print(f"STM32 mode on {PORT}")
    else:
        tasks.append(sim_task())
        print("Simulated STM32 mode (no serial port given)")
    app = web.Application()
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/", page)
    app.router.add_get("/{name}", page)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(HERE / "server.crt", HERE / "server.key")
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8443, ssl_context=ctx).start()
    print("Demo 1: https://moontashir.tail9fda8f.ts.net:8443/vr.html")
    print("Demo 2: https://moontashir.tail9fda8f.ts.net:8443/world.html")
    await asyncio.gather(*tasks)


asyncio.run(main())
