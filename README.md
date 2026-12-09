# SENTINEL

Remote operation of an unmanned ground vehicle (UGV) over 4G, viewed through a phone VR headset.

The [`Demo`](Demo) folder holds two working demos that run on one laptop, two phones and an optional STM32 Nucleo, all connected through a [Tailscale](https://tailscale.com) VPN that works over 4G or Wi-Fi.

| Demo | What it shows | Page |
|---|---|---|
| **1. 4G video to VR** | A phone camera streams live video over WebRTC; a second phone in a VR headset shows it in stereo. | `vr.html` |
| **2. VR world** | A 3D world with a UGV you drive from the keyboard or a PS4 controller, seen in stereo VR with head tracking. | `world.html` |

## Repository layout

```
Demo/
├── server.py                                HTTPS + WebSocket server, STM32 bridge, UGV physics
├── mediamtx.yml                             MediaMTX settings for the WebRTC video relay
├── SENTINEL_Protocol_and_Architecture.pdf   Full protocol and architecture reference
└── static/
    ├── world.html                           Demo 2: stereo VR world (three.js)
    └── vr.html                              Demo 1: stereo WebRTC video player
```

## Architecture

```
Phone C (camera) ──WHIP──▶ MediaMTX :8889 ──WHEP──▶ Phone A (VR headset: vr.html / world.html)
                                                         ▲
STM32 Nucleo ◀──USB serial──▶ server.py :8443 ◀──WSS────┤
 (optional)     115200 8N1    pages, /ws, physics        └── Laptop browser (world.html)
                                                               ▲
                                                        PS4 controller (Bluetooth)
```

- **Video** uses WebRTC (H.264 + Opus) relayed by MediaMTX without re-encoding.
- **Control** uses WebSocket JSON messages with the same fields as MAVLink `MANUAL_CONTROL`.
- **The STM32 link** uses the SENTINEL UART frame: `0xAA`, type, length, payload, CRC-8 (polynomial `0xD5`).
- **The UGV pose** is computed once on the server and broadcast to every page, so the laptop and the headset always show the same UGV.

See [`SENTINEL_Protocol_and_Architecture.pdf`](Demo/SENTINEL_Protocol_and_Architecture.pdf) for the full message formats, ports and timing.

## Requirements

- Python 3.10 or newer, with `aiohttp` (and `pyserial` if you use a real STM32)
- [MediaMTX](https://github.com/bluenviron/mediamtx/releases) for Demo 1
- Tailscale on the laptop and both phones
- A TLS certificate for the laptop's Tailscale name (browsers only allow the camera, motion sensors and gamepad over HTTPS)

```powershell
pip install aiohttp pyserial
```

## Setup

1. **Certificate.** On the laptop, create a certificate for its Tailscale name and save it in `Demo` as `server.crt` and `server.key`:

   ```powershell
   tailscale cert --cert-file server.crt --key-file server.key <laptop-name>.<tailnet>.ts.net
   ```

   These files are private and are ignored by git. Never commit them.

2. **MediaMTX (Demo 1 only).** Put `mediamtx.exe` in `Demo` next to `mediamtx.yml`. In `mediamtx.yml`, set `webrtcAdditionalHosts` to the laptop's Tailscale IP.

## Running

From the `Demo` folder:

```powershell
python server.py          # simulated STM32: no hardware needed
```

```powershell
python server.py COM5     # real STM32 Nucleo on that serial port
```

```powershell
.\mediamtx.exe            # Demo 1 video relay
```

Then open these pages over Tailscale:

| Page | URL |
|---|---|
| Camera (Phone C) | `https://<laptop>.ts.net:8889/cam/publish` |
| Demo 1 video (Phone A) | `https://<laptop>.ts.net:8443/vr.html` |
| Demo 2 world (Phone A or laptop) | `https://<laptop>.ts.net:8443/world.html` |

Restart `server.py` whenever `world.html` changes: the server keeps the obstacle list sent by the first page that connects.

## Demo 2: driving

Press **Space** (or Cross on the controller) to arm before driving.

| Action | Keyboard | PS4 controller |
|---|---|---|
| Drive forward / back | `W` / `S` or arrow keys | Left stick |
| Steer | `A` / `D` | Right stick |
| Arm | `Space` | Cross |
| Stop | `X` | Circle |
| Chase / onboard camera | `V` | Triangle |
| Recenter head tracking | `C` | Options |
| Flip the picture | `F` | Share |
| VR view size | `-` / `=` | |
| Field of view | `9` / `0` | |

**Driving model.** The UGV speeds up gradually: about 5 m/s after 2 s and its 10 m/s top speed after about 8 s. Reverse tops out at 4 m/s. Easing off the stick lets it roll to a stop. Pulling the stick against the direction of travel brakes hard. Steering gets gentler at speed. Hitting an obstacle stops the UGV dead. To tune this, edit `VMAX`, `VMAX_REV`, `ACCEL`, `BRAKE` and `COAST` at the top of `server.py`.

**Safety rules**, the same on the STM32 and in simulated mode:

- Only one page drives at a time: the last one to move a stick or key. Other pages watch.
- The UGV starts disarmed.
- In 4G mode, throttle is limited to 40 % around neutral. Full stick at that limit is the UGV's 10 m/s top speed in the world.
- If no drive command arrives for 1 s, throttle and steering go to neutral.
- If the driving page closes, the UGV stops and must be armed again.

**Graphics.** The start screen offers three settings: *Performance*, *Balanced* and *Ultra*. Each device remembers its choice. Phones default to Balanced and computers to Ultra. Pick a lower setting if the headset view stutters.

## Notes

- The PDF predates the driving model above. It describes the older fixed-speed `SIM_SCALE` mapping. The server now also sends `v`, the UGV's speed in m/s, in its state messages.
- `world.html` loads three.js from the jsdelivr CDN, so the viewing device needs internet access.
