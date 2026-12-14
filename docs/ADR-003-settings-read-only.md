# ADR-003: Remove the System tab; settings are read-only

**Status:** Accepted and implemented (2026-12-14)

## Context
The System tab let anyone at the touchscreen change the chamber setup: serial port, baud rate, Modbus address, poll interval, comm timeout, min/max setpoint limits, the on-stop rule, the ambient setpoint, and the arrival band and timeout. The setup is fixed for this chamber, and operators should not be able to change it. In particular, they should not be able to widen the setpoint limits or break the F4 link.

## Decision
1. **UI:** the System tab, its editors, the live-link status panel and the simulator's demo panel are removed. The tabs are RUN, PROFILES and CALIBRATE (keys 1–3). The UI no longer sends `settings` when it saves presets or channels.
2. **Backend:** `PUT /api/config` ignores a `settings` key and logs a warning. Presets and channels in the same request still save. Hiding the tab is not enough on its own, because anything that can reach the API could still send settings.
3. **Changing settings:** edit the `settings` block in `data/config.json` on the Pi with the service stopped, then start it and reload the screen (see README, *Changing settings*). This needs SSH access and sudo.

## Consequences
- The values are still used and still shown where they matter: the ambient value on GO TO AMBIENT, the limits in the setpoint keypad hint, and the arrival band in the profile editor.
- F4 link details (port, last reply, F4 mode, last error) are no longer on screen. The top bar still shows the F4 and TC hat status, and the full details are in `/api/state` and `journalctl -u thermal-chamber`.
- Simulator only: the speed control moved to the `?speed=N` URL option. The fake F4 alarm button is gone; `?fault` still simulates comm loss.
- Calibration (CALIBRATE tab) is still editable from the touchscreen. Locking it is a separate decision.
