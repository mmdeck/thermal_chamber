# TJR Chamber Controller

A touchscreen controller for a Tenney TJR (Watlow F4) on a Raspberry Pi 4, with 8 T-type thermocouples on a Sequent hat. It runs step profiles (hold a temperature for a duration, optionally waiting for the chamber to arrive), does manual setpoint control and calibration, and raises comms-loss faults. Design rationale is in [docs/ADR.md](docs/ADR.md) and [docs/ADR-002-UI-changes.md](docs/ADR-002-UI-changes.md).

## Layout
```
server.py          backend: TC hat + F4 Modbus RTU + profile runner + JSON API (127.0.0.1:8080)
ui/index.html      touchscreen UI (live when served by the Pi; simulator when opened as a file)
deploy/            systemd unit, kiosk launcher, Firefox prefs, labwc autostart
tools/             F4 probe / PID read / PID write+rollback, live test profile script
data/              config.json (presets, channels, calibration), f4_pid_original.json (factory PID)
logs/              live test results (cooling tuning runs 1–3)
tests/             unit tests for step profiles: python -m unittest discover -s tests (no hardware needed)
docs/              ADR.md (architecture decisions, review findings), ADR-002 (UI changes, step profiles)
```

## Previewing the UI without the chamber
Open `ui/index.html` straight from disk in a browser and it runs on simulated data. `?demo` runs the first profile 25 min in, `?wait` does the same with every step waiting for arrival, `?fault` cuts the fake F4 link, `?speed=60` runs the fake chamber 60× faster, and `#profiles` / `#cal` open a tab. On a laptop, mouse wheel zooms the chart's time axis, Shift+wheel zooms temperature, and double-click resets.

## On the Pi (`thermal_chamber@10.30.1.241`, app in `~/thermal_chamber`)
| Task | Command |
|------|---------|
| Restart backend | `sudo systemctl restart thermal-chamber` |
| Backend logs | `journalctl -u thermal-chamber -f` |
| Reload screen | `pkill -f "^/usr/lib/firefox/firefox --kiosk"` (it respawns) |
| Restore factory F4 PID | `sudo systemctl stop thermal-chamber && python3 f4tune_write.py rollback && sudo systemctl start thermal-chamber` |

## Changing settings
There is no settings screen: setup (serial port, Modbus address, poll and comm timeout, setpoint limits, on-stop rule, ambient setpoint, arrival band and timeout) is fixed and can't be changed from the touchscreen or the API ([ADR-003](docs/ADR-003-settings-read-only.md)). To change it, edit the `settings` block of `data/config.json` on the Pi with the service stopped, because the server rewrites the file whenever presets or channels are saved:
```
sudo systemctl stop thermal-chamber
nano ~/thermal_chamber/data/config.json
sudo systemctl start thermal-chamber
pkill -f "^/usr/lib/firefox/firefox --kiosk"   # reload the screen so it picks up the new values
```

## Updating an existing Pi
`server.py`, `ui/index.html` and the config format change together, so deploy them together (an old server cannot run the new UI's step profiles).
1. Copy `server.py` to `~/thermal_chamber/`, `ui/index.html` to `~/thermal_chamber/ui/`, and `deploy/user.js` to `~/thermal_chamber/user.js` (the kiosk copies it into its Firefox profile at launch).
2. `sudo systemctl restart thermal-chamber`. On first start the server **deletes all old ramp presets** from `data/config.json` (it logs each one) and adds the example step preset. Channels, calibration and settings are kept.
3. Reload the screen: `pkill -f "^/usr/lib/firefox/firefox --kiosk"`.

## Deploy to a fresh Pi
1. Enable I²C (`sudo raspi-config nonint do_i2c 0`) and install Firefox. pyserial ships with the OS. Install the hat library: `pip install --user --break-system-packages smtc`.
2. Copy `server.py`, `ui/` and `deploy/kiosk.sh` + `deploy/user.js` to `~/thermal_chamber/`, and `data/config.json` to `~/thermal_chamber/data/`.
3. Install the service: `sudo cp deploy/thermal-chamber.service /etc/systemd/system/ && sudo systemctl enable --now thermal-chamber`.
4. Set up the kiosk: `cp deploy/labwc-autostart ~/.config/labwc/autostart`, disable blanking (`sudo raspi-config nonint do_blanking 1`), then reboot.

## Hardware
F4 on `/dev/ttyUSB0` (FTDI), 9600 8N1, Modbus address 1. Hat at I²C 0x16. Enclosure plug labels map to hat channels as `CH1..8 = hat 8,7,2,1,5,6,3,4`.
