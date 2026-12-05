# TJR Chamber Controller

A touchscreen controller for a Tenney TJR (Watlow F4) on a Raspberry Pi 4, with 8 T-type thermocouples on a Sequent hat. It runs time/temperature profiles, does setpoint control and calibration, and raises comms-loss faults. Design rationale is in [docs/ADR.md](docs/ADR.md).

## Layout
```
server.py          backend: TC hat + F4 Modbus RTU + profile runner + JSON API (127.0.0.1:8080)
ui/index.html      touchscreen UI (live when served by the Pi; simulator when opened as a file)
deploy/            systemd unit, kiosk launcher, Firefox prefs, labwc autostart
tools/             F4 probe / PID read / PID write+rollback, live test profile script
data/              config.json (presets, channels, calibration), f4_pid_original.json (factory PID)
logs/              live test results (cooling tuning runs 1–3)
docs/ADR.md        architecture decisions and review findings
```

## On the Pi (`thermal_chamber@10.30.1.241`, app in `~/thermal_chamber`)
| Task | Command |
|------|---------|
| Restart backend | `sudo systemctl restart thermal-chamber` |
| Backend logs | `journalctl -u thermal-chamber -f` |
| Reload screen | `pkill -f "^/usr/lib/firefox/firefox --kiosk"` (it respawns) |
| Restore factory F4 PID | `sudo systemctl stop thermal-chamber && python3 f4tune_write.py rollback && sudo systemctl start thermal-chamber` |

## Deploy to a fresh Pi
1. Enable I²C (`sudo raspi-config nonint do_i2c 0`) and install Firefox. pyserial ships with the OS. Install the hat library: `pip install --user --break-system-packages smtc`.
2. Copy `server.py`, `ui/` and `deploy/kiosk.sh` + `deploy/user.js` to `~/thermal_chamber/`, and `data/config.json` to `~/thermal_chamber/data/`.
3. Install the service: `sudo cp deploy/thermal-chamber.service /etc/systemd/system/ && sudo systemctl enable --now thermal-chamber`.
4. Set up the kiosk: `cp deploy/labwc-autostart ~/.config/labwc/autostart`, disable blanking (`sudo raspi-config nonint do_blanking 1`), then reboot.

## Hardware
F4 on `/dev/ttyUSB0` (FTDI), 9600 8N1, Modbus address 1. Hat at I²C 0x16. Enclosure plug labels map to hat channels as `CH1..8 = hat 8,7,2,1,5,6,3,4`.
