# Thermal Chamber Controller: Architecture Decision Review

System: Raspberry Pi 4 + 22" 1920×1080 touchscreen driving a Tenney TJR (Watlow F4) and reading 8 T-type thermocouples.
Status as of 2026-12-04: running live on the chamber; SIFT logging not yet built.

## System at a glance

```
Touchscreen ── Firefox (kiosk) ── http://127.0.0.1:8080 ── server.py ─┬─ RS-232 (FTDI) ── Watlow F4 ── Tenney TJR
                 ui/index.html          JSON API            (threads)  └─ I²C ── Sequent 8-TC hat ── 8× type T
```

The F4 does all closed-loop temperature control. The Pi only writes setpoint 1 and monitors.

## Decisions

| # | Decision | Alternatives considered | Rationale / consequences |
|---|----------|-------------------------|--------------------------|
| 1 | **Pi 4 on Raspberry Pi OS (Debian 13, labwc/Wayland)**, autologin desktop | Industrial HMI or PC | Cheap and already on hand. The hat is Pi-native. |
| 2 | **UI is a single self-contained HTML file** (vanilla JS, canvas charts, no CDN or framework) | React/Vue build; Qt/PyQt app | Works offline, has no build step, and the same file runs on a laptop for design work. The cost is one large file with no type checking. |
| 3 | **Fixed 1920×1080 stage scaled to fit**, touch-first, on-screen keypad and keyboard | Responsive layout | Pixel-exact for the target screen; previews on a laptop look identical. |
| 4 | **Firefox kiosk launched from labwc autostart** with a respawn loop and a dedicated profile (`user.js`) | Chromium kiosk; Electron | Firefox was already installed. Its profile turns off first-run prompts, session restore, pinch zoom and swipe navigation. |
| 5 | **Backend is one Python file** using only the stdlib HTTP server and threads, plus pyserial and sm_tc | FastAPI/Flask; Node | No pip installs or venv on the Pi, and it is easy to read. Throughput is limited (fine for one client). |
| 6 | **API bound to 127.0.0.1 only**, no authentication | LAN-exposed API with auth | Only the kiosk can command the chamber. Remote work goes through SSH. |
| 7 | **Hand-rolled Modbus RTU client** (functions 03 and 06 only) at 9600 8N1, address 1 | minimalmodbus / pymodbus | Needs only about 40 lines and has no dependencies. The register map comes from the Watlow F4S/D manual, chapter 7 (100 PV, 101 input error, 102/106 alarms, 103/107 output %, 200 mode, 300 SP1, 606 decimals, 901 units). |
| 8 | **The Pi runs profiles itself**: since [ADR-002](ADR-002-UI-changes.md), profiles are **steps** (jump SP1 to a temperature and hold it for a duration, optionally only counting once the chamber has arrived), with repeat loops. Linear ramps between time/temperature points were removed. | Programming and running the F4's built-in profiles | Unlimited steps and loops, and native UI and editing. Trade-off: a profile depends on the Pi; if the Pi stops, the F4 holds the last setpoint. |
| 9 | **Fail-safe on comms loss**: no F4 reply for `commTimeout` (6 s) declares the link lost, stops all writes, halts the profile (`fault`) and requires the operator to resume | Auto-resume; keep retrying writes | The chamber never acts on stale commands, and the operator sees a blocking banner. The Tenney's independent over-temperature cutout stays the hard safety. |
| 10 | **Setpoint limits enforced in the backend** (−70 to 180 °C), not only in the UI | UI-only checks | Protects against UI bugs. |
| 11 | **All TC channels forced to type T at startup**; enclosure plug labels come from a fixed map, `PLUG=[4,3,7,8,5,6,2,1]` | Per-channel type selection | All probes are T-type, and the map matches the enclosure plug labels rather than the hat's own numbering. |
| 12 | **Calibration** is per channel, 1-point offset or 2-point gain+offset, stored in config and applied in the UI | Applied in the backend | Simple to build, but corrected values exist only in the browser (see R2). |
| 13 | **Persistence**: presets, channels, calibrations and settings go in `data/config.json`, written atomically. History is an in-memory 24 h ring at 2 s. | SQLite; files on disk | Simple, but history and run state are lost on restart (see R3). |
| 14 | **The F4 cooling loop changed from on/off to time-proportioned PID** (1B proportional band 0 → 3.0 °C; heat band 0.5 → 2.0 °C; heat reset 0.04 → 0.30 rpm). Factory values are kept in `data/f4_pid_original.json`. | Leave factory tuning | Removed the ±2 °C sawtooth on cooling. Tuning is **not final** (run 3 overshoots the hold by +0.7 °C), and the change may conflict with the Tenney warranty (manual §3.7). |
| 15 | **Simulator built into the UI**, active when the page is opened from `file://` | Separate mock server | Lets the UI be designed and demoed with no hardware. |

## Review findings and risks (highest first)

| ID | Finding | Recommendation |
|----|---------|----------------|
| R1 | SSH uses password authentication with a weak password, on the shared Wi-Fi. | Switch to key-only SSH and change the password. |
| R2 | Calibrated temperatures are computed only in the browser, so SIFT logging would get raw values. | Move calibration into `server.py` and expose both raw and corrected values. |
| R3 | A backend restart or reboot loses the running profile and its history; the chamber holds the last setpoint. | Persist run state (and a rolling local log) to disk. Offer "resume interrupted profile" at startup. |
| R4 | The F4 PID tuning is still a trade-off between ramp tracking and overshoot. | Run F4 auto-tune at about 20 °C, re-test with `tools/livetest.py`, and record the final values. Confirm with Tenney (warranty). |
| R5 | The `PLUG` map, the default preset and the step-runner logic (the UI simulator mirrors `Chamber._tick`) are duplicated in `server.py` and `ui/index.html`. | Make the server the single source and serve it through `/api/config`. |
| R6 | F4 alarm and input-error codes are shown raw; their meanings weren't found in the manual text. | Map them from the chamber's Tenney test report or the F4 front panel. |
| R7 | The output % registers have 2 implied decimals and cooling reads negative; this was found empirically. | Keep the comments in the code. Re-verify after any F4 firmware or config change. |
| R8 | Automated tests cover only the step-profile logic (`tests/test_steps.py`). Everything else is verified by live tests (`logs/`) and the UI by hand. | Add a fake-serial F4 test for the Modbus client and the comm-loss path. |
| R9 | `PUT /api/config` replaces whole sections (last writer wins). | Acceptable with a single kiosk client; revisit if remote editing is added. |
| R10 | `eth0` keeps the static link-local profile `direct` (169.254.152.10) used during setup. | Keep it as a service port, or delete it with `nmcli con delete direct`. |

## Open items
- SIFT integration (options: stream, batch upload, hybrid with local buffer, existing gateway). The hybrid option is recommended.
- Finish F4 tuning (R4).
- The cooling output on this Tenney mostly sits at 0% because the refrigeration runs continuously against the heater; the heat % is the meaningful control signal.
