# ADR-002: Touchscreen UI changes (step profiles, manual/profile pane, plot zoom)

Status: **Accepted and implemented** on 2026-12-04; not yet deployed to the Pi (see *Implementation notes* at the end)
Date: 2026-12-04
Source: [`UI_Changes_12_4_26.txt`](UI_Changes_12_4_26.txt), plus the operator's answers to design questions (recorded below)
Related: [ADR.md](ADR.md). This supersedes decision 8's interpolated ramps and adds to R5.

## Context

The change list asks for six things:

1. Lock the browser so the user cannot zoom the page.
2. Touch pan and zoom on the plots.
3. Fill the thermocouple tiles at the bottom of the Run screen with their channel colour.
4. Make it clear whether a profile is loaded.
5. Add a hysteresis band to the rising/falling indicators so they stop flickering.
6. Change profiles to **step changes held for a duration** (e.g. 20 min @ 30 °C → 40 min @ 100 °C → 30 min @ −70 °C).

Items 1, 3 and 5 are UI-only. Items 4 and 6 also need changes to `server.py`, because the backend runs profiles (ADR decision 8) and owns the run state. Item 2 is UI-only but is the most involved interaction work.

## Operator decisions (from Q&A, 2026-12-04)

| Question | Answer |
|---|---|
| Step profiles vs ramps | **Replace ramps.** Every profile is a list of steps. |
| When a step's duration starts counting | **Per step**: each step has a "wait for arrival" toggle. |
| Arrival tolerance and timeout | **One global band plus a timeout warning.** The profile keeps waiting after the timeout. |
| Existing ramp presets | **Delete them** and ship one example preset (20 min @ 30, 40 min @ 100, 30 min @ −70). |
| Repeat loops | **Keep**, applied to steps. |
| Plot pan/zoom | **Separate gestures**: horizontal pinch zooms time, vertical pinch zooms temperature. |
| Profile vs manual display | Distinguish a **single user setpoint** from a **profile**. With no profile, show the set temperature below the actual temperature. With a profile loaded, show its name and the live tracker. |
| Returning to manual | **UNLOAD button** (needs a backend endpoint). |

## Decisions

### D1. Step profile data model (replaces time/temperature points)

```json
{ "id": "p1", "name": "Example step test", "kind": "step",
  "steps":  [ {"dur": 1200, "temp": 30,  "wait": false},
              {"dur": 2400, "temp": 100, "wait": false},
              {"dur": 1800, "temp": -70, "wait": false} ],
  "repeat": {"on": false, "from": 1, "to": 2, "count": 2} }
```

- `dur` is in seconds and edited as h:mm or minutes, minimum 1 min. `temp` is in °C and must be within `minSP`..`maxSP`. `wait` is the "wait for arrival" flag.
- **Repeat** works on steps: steps `from`..`to` (1-based, inclusive) form a block that runs `count` times in total, then the remaining steps follow. Unlike ramps, a single step (`from == to`) is a valid loop.
- `kind: "step"` is stored explicitly so a future format can be told apart.
- The setpoint **jumps** to the step temperature when the step begins. Nothing is interpolated.

### D2. Step runner semantics (backend `server.py`, mirrored by the UI simulator)

Run state gains these fields: `stepIdx` (index into the expanded list), `stepElapsed` (soak time counted toward `dur`), `phase` (`waiting` | `soaking`), `waitSince`, and `arriveLate` (bool).

The runner ticks every 0.5 s, as today:

1. **On entering a step**, it writes SP = step temperature (forced write). If `wait` is on, `phase = waiting`; otherwise `phase = soaking`.
2. **While waiting**, the step timer does not run. The step counts as arrived when a fresh F4 PV is within ±`arriveBand` of the step temperature; then `phase = soaking`.
   - If it has waited longer than `arriveTimeout` minutes, it sets `arriveLate`. This raises a yellow warning banner: *"STEP 2 HAS NOT REACHED 100.0 °C AFTER 60 MIN · STILL WAITING"*. The operator can ACK it, and the profile keeps waiting.
3. **While soaking**, `stepElapsed += dt`. When `stepElapsed ≥ dur`, the runner moves to the next step.
4. Once arrived, the timer keeps running even if PV later drifts out of the band. The band is only an arrival test, not a guaranteed soak.
5. **Pause** freezes `stepElapsed` and the wait timer; the chamber holds its setpoint. **Resume** continues the same phase. **Fault** (comm loss) behaves as today: the profile halts, the operator resumes, and the setpoint is re-asserted.
6. **After the last step** the run is `complete` and the existing `onStop` rule applies (hold the setpoint or go to ambient).

`elapsed` stays as wall-clock run time, excluding pauses. *Remaining* is the sum of the remaining step durations. When a waiting step is ahead or in progress, it is shown as a minimum (`≥ 1:10:00`), because arrival time is unknown.

New settings, on the System tab under *Profile behavior* (the System tab was later removed; see ADR-003):

| Setting | Default | Range |
|---|---|---|
| `arriveBand` (arrival band) | ±2.0 °C | 0.1–20 °C |
| `arriveTimeout` (arrival timeout warning) | 60 min | 0 = off, up to 1440 min |

The **ramp warning** setting (`maxRamp`) is removed from the System tab, since steps have no ramp. The backend will ignore the key if it is still in `config.json`.

### D3. Backend API changes

- `POST /api/run/select` accepts step presets only; `validate_preset` is rewritten for `steps`.
- `POST /api/run/clear` (new) unloads the profile when it is not active (status idle or complete). It returns 400 if a profile is running, paused or faulted.
- `GET /api/state`: `run` gains `stepIdx`, `stepElapsed`, `phase`, `waitSince` and `arriveLate`, and `run.preset.exp` becomes the expanded step list. `POST /api/ack` also clears the `arriveLate` banner.
- `expand`/`interp` are replaced by `expand_steps` (repeat expansion) and `scheduled_sp` (setpoint and schedule position for charts).

### D4. Migrating existing presets

On startup, `Config` drops any preset without `kind: "step"` and logs each one it removes. If none remain, it adds the example preset. The repo's `data/config.json` and the `DEFAULT_PRESETS` in both `server.py` and `ui/index.html` become the single example.
**Consequence:** the five current presets on the Pi, including the operator-made *Range Cycle*, are deleted the first time the new server starts. The operator confirmed this.

### D5. Run screen: manual pane vs profile pane (item 4)

The right-hand column keeps the **Chamber** panel (big PV, rate, output, F4 alarms). The panel below it switches between two modes:

- **Manual (no profile loaded):** header *MANUAL SETPOINT*. It shows a large **SETPOINT** value directly beneath the chamber temperature, about the same scale as the PV, with the PV − SP difference. It has a **SET TEMPERATURE** button and a secondary **LOAD PROFILE** button. The top-bar MODE reads **MANUAL**.
- **Profile loaded:** header *PROFILE · {status}*. It shows:
  - the profile name in large text
  - a current-step line: *STEP 2/3 · 100.0 °C · SOAK 12:30 / 40:00*, or *WAITING FOR 100.0 °C ±2.0 · 3:10*
  - the live mini tracker (staircase), progress bar and elapsed/remaining/cycle stats
  - the controls. START, PAUSE, RESUME and STOP appear **only** in profile mode. **UNLOAD** appears when the profile is idle or complete.

  SET TEMPERATURE is hidden while a profile is loaded.

  The top-bar MODE reads READY, RUNNING, PAUSED, FAULT or COMPLETE. Today's IDLE becomes READY when a profile is loaded and MANUAL when none is.

### D6. Step profile editor (Profiles tab)

- Table columns are **# · DURATION · TEMPERATURE · WAIT (toggle) · delete**, replacing Time/Temp/Ramp. ADD STEP appends a copy of the last step.
- The repeat control is unchanged in look, with *STEPS from TO to × count*. The loop rows are highlighted as today.
- The preview draws a staircase. Steps with *wait* on are marked with a ⧗ glyph, and the stats read *DURATION 1:30 H (+ WAITS) · MIN · MAX · STEPS n*.
- Validation: at least 1 step, every temperature within limits, every duration ≥ 1 min, and a valid repeat range. The ramp warnings are removed.

### D7. Charts with step profiles

- **Main chart:** the projected setpoint ahead of "now" is drawn as a dashed staircase that assumes instant arrival. While a step is waiting, the projection shifts right as time passes.
- **Mini tracker:** the x-axis is *schedule time* (the sum of durations). The marker sits at completed duration plus `stepElapsed`. While waiting, the marker holds at the step start and blinks.
- **PROFILE** window: runs from the start of the run to now plus the remaining scheduled time.

### D8. Touch pan and zoom on plots (item 2)

This applies to the **main chart** and the **profile preview**. The mini tracker stays non-interactive: it is small and sits inside a tappable area.

- **Two-finger pinch:** the axis is locked at gesture start from the finger orientation. If |dx| ≥ |dy| it zooms the **time** axis about the midpoint between the fingers; otherwise it zooms the **temperature** axis.
- **One-finger drag** pans time, and also pans temperature if the temperature axis has been manually zoomed.
- **Double-tap** resets both axes.
- While the time axis is zoomed or panned, the main chart **stops following live data**. The toolbar shows an amber **▶ LIVE** button that resets the view, as does pressing any 10M/1H/8H/ALL/PROFILE button.
- Once the temperature axis is manually zoomed, it stops auto-scaling until reset. It still auto-scales when only time is zoomed.
- Limits: minimum time span 60 s, maximum the full data range (or the profile length for the preview); minimum temperature span 0.5 °C. Pan is clamped to the data.
- Implemented with Pointer Events on the canvas (`touch-action: none`). On a laptop, mouse wheel zooms time and Shift+wheel zooms temperature, for development.

### D9. Locking page zoom (item 1)

These measures together:

- **CSS:** change `touch-action` from `manipulation` to `none` on the stage, and to `pan-y` only on the scroll areas (preset list, tables, choice lists). `manipulation` still lets the browser pinch-zoom; it only blocks double-tap zoom.
- **JS:** call `preventDefault` on Ctrl+wheel, on `gesturestart`/`gesturechange`, and on Ctrl + `+` `-` `0`.
- **`deploy/user.js`** additions: `mousewheel.with_control.action = 1` (Ctrl+wheel scrolls), and `browser.gesture.pinch.in`/`out` and `.latched` set to empty. `apz.allow_zooming = false` is already set.
- **Deploy:** `kiosk.sh` copies `~/thermal_chamber/user.js` into the profile at every launch. Copy the new `deploy/user.js` there and restart the kiosk.

### D10. Coloured thermocouple tiles (item 3)

- **Enabled and plotted:** the tile background is the channel colour and the text is black (`#000`). All 8 colours are light enough for black text to clear WCAG AA contrast. The header strip is the same colour darkened about 25 %, and the eye icon is black.
- **Enabled but hidden from the plot:** dark background, a 4 px border in the channel colour, and muted text. Plotted vs hidden must still be obvious at a glance.
- **Disabled:** grey, unchanged.
- Rate text keeps the ▲/▼/■ glyphs. It is black on coloured tiles and no longer uses green and red there, so it reads on any fill.

### D11. Hysteresis on rising/falling indicators (item 5)

Today the state flips at ±0.05 °C/min, with no hysteresis.

- Each indicator (the chamber RATE and the 8 tiles) keeps a state: *rising*, *steady* or *falling*.
  - It enters *rising* when the rate is above **+0.20 °C/min** and leaves it when the rate falls below **+0.10 °C/min**. *Falling* mirrors this.
  - The shown number is still the measured rate; only the arrow and colour follow the latched state.
- The rate estimate keeps its current method: the mean of the last 10 s minus the mean of the 10 s about a minute earlier.
- The thresholds are code constants (`RATE_ENTER = 0.20`, `RATE_EXIT = 0.10`), not settings. They are easy to tune after watching the live chamber.

## Consequences

**Positive**
- Profiles match how the tests are actually specified (hold at a temperature for a duration).
- Wait-for-arrival guarantees soak time where it matters.
- The operator can always tell manual control from profile control.
- Plots can be inspected after the fact without leaving the Run screen.

**Negative / risks**
- **Backend and UI must be deployed together.** A new UI against the old server, or the reverse, cannot run profiles.
- **Ramped profiles are gone.** A controlled ramp rate (e.g. 2 °C/min for thermal-shock limits) would need a new feature. Steps rely on the F4/Tenney to change temperature at full rate.
- Existing presets are deleted (D4).
- `tools/livetest.py` builds a ramp preset; it will be rewritten to a step test.
- Pan/zoom adds gesture code to a file that has no tests. It is verified by hand in the simulator and on the touchscreen.
- R5 (duplicated defaults) is still open: the example preset lives in both `server.py` and `ui/index.html`.

## Implementation plan (each phase checked in the simulator before the next)

| Phase | Items | Files |
|---|---|---|
| 1 | D9 zoom lock, D10 tile colours, D11 hysteresis | `ui/index.html`, `deploy/user.js` |
| 2 | D1–D4, D6, D7: step model, runner, API, migration, editor, charts | `server.py`, `ui/index.html`, `data/config.json`, `tools/livetest.py` |
| 3 | D5 manual/profile pane, UNLOAD, arrival banner | `ui/index.html` (uses phase 2's API) |
| 4 | D8 pan and zoom | `ui/index.html` |
| 5 | Docs: update ADR.md decision 8 and the README, mark this ADR *Accepted* | `docs/`, `README.md` |

**Verification**
- **UI changes:** check each one in the built-in simulator (opened from disk, `?demo`, `?fault`).
- **Step runner:** Python unit tests (`tests/test_steps.py`) for `expand_steps`, `validate_preset` and the runner's wait/soak/pause logic with a fake clock and fake PV. These address part of R8.
- **Deployment:** `server.py`, `ui/index.html`, `user.js` and the migrated config go to the Pi together. Then a short step test runs on the chamber with `tools/livetest.py`.

## Implementation notes (where the build differs from the text above)

- **D2:** run state stores `waitElapsed` (wait time accumulated, excluding pauses) instead of `waitSince`, so pausing freezes the arrival timeout as well. The banner ACK is stored as `arriveAcked`.
- **D7:** while a step is waiting, the mini-tracker marker turns **yellow** instead of blinking. A blink would only redraw once a second on the live screen.
- **D6:** durations display as `20 min` / `1 h 30 min`; the keypad still accepts minutes or h:mm. The *Wait* column header reads *Wait to arrive*, with ON/OFF toggles.
- **System tab:** with the two arrival rows added, the panels are arranged in two columns (controller and logging | limits and profile behavior) so the page fits 1080 px.
- **Simulator dev helpers:** `?demo` loads the first preset and runs it 25 min in; `?wait` does the same with every step set to wait. The simulator now starts in manual mode with no profile loaded.
- **Added after review: GO TO AMBIENT button** in the top bar, left of MODE. It shows the ambient value (System tab → *Ambient setpoint*). Tapping it asks for confirmation, then sends that setpoint through the normal `/api/setpoint` call, so the backend's limits and checks apply. It is disabled while a profile is running, paused or faulted, and while the F4 is not responding. If a profile is loaded but idle or complete, it stays loaded.
- **Tests:** `tests/test_steps.py` (17 tests, `python -m unittest discover -s tests`), all passing. The UI was checked with headless-browser screenshots of the simulator plus scripted wheel, pinch, double-tap, pause/stop/unload and arrival-timeout flows. Real-touch behaviour still needs checking on the touchscreen.

## Defaults chosen without asking (please confirm or change)

- Example preset: all three steps have *wait* **off**.
- Arrival band ±2.0 °C, arrival timeout 60 min.
- Hysteresis +0.20 / +0.10 °C/min.
- Pan/zoom applies to the main chart and the preview, not the mini tracker.
- Hidden tiles use a coloured outline instead of a fill.
