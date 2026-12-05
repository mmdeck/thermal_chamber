#!/usr/bin/env python3
"""Thermal chamber backend.

* Reads the Sequent Microsystems 8-thermocouple hat (all channels type T).
* Talks to the Tenney TJR's Watlow F4 over RS-232, Modbus RTU:
  polls process value / setpoint / output power / alarms, writes setpoint 1.
* Runs time/temperature profiles (with repeat loops) by writing the
  interpolated setpoint to the F4 every second.
* If the F4 stops answering for longer than the comm timeout, the link is
  declared lost: all writes stop and a running profile is halted until the
  operator resumes it.
* Serves the touchscreen UI and a JSON API on http://127.0.0.1:8080.

Register numbers are from the Watlow Series F4S/D user manual, chapter 7.
"""
import collections
import copy
import json
import logging
import os
import struct
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import serial

try:
    import sm_tc
except ImportError:  # allows running the server on a dev machine
    sm_tc = None

ROOT = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(ROOT, "ui")
DATA_DIR = os.path.join(ROOT, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
HOST, PORT = "127.0.0.1", 8080

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("chamber")

M, H = 60, 3600
HISTORY_SECONDS = 24 * H
SAMPLE_PERIOD = 2.0

# Watlow F4 Modbus registers (holding registers, function 03 read / 06 write)
REG_PV = 100        # input 1 value, signed, implied decimals (REG_IN1_DEC)
REG_IN1_ERR = 101   # input 1 error status, 0 = none
REG_ALARM1 = 102    # alarm 1 status, 0 = none
REG_PWR_1A = 103    # % power output 1A, x100 (heat on the Tenney, verified)
REG_ALARM2 = 106    # alarm 2 status, 0 = none
REG_PWR_1B = 107    # % power output 1B, x100 (cool on the Tenney)
REG_OPMODE = 200    # 0 terminate/static, 1 pre-run, 2 running, 3 holding (F4's own profiles)
REG_SP1 = 300       # set point 1, read/write, same scaling as PV
REG_IN1_DEC = 606   # input 1 decimal places
REG_UNITS = 901     # 0 = F, 1 = C

COLORS = ["#4af6c3", "#ff7ac6", "#4da3ff", "#ffe14a", "#b98cff", "#ff6a3d", "#8ce04a", "#e0b080"]
NOCAL = {"mode": "none", "offset": 0, "gain": 1, "pts": [], "date": None}
DEFAULT_SETTINGS = {
    "port": "/dev/ttyUSB0", "baud": 9600, "addr": 1, "poll": 2, "commTimeout": 6,
    "minSP": -70, "maxSP": 180, "maxRamp": 5, "onStop": "hold", "ambient": 25,
}
# Enclosure plug label for each hat channel (index 0 = hat CH1). The plugs on the chamber
# enclosure are labelled differently from the hat's own channel numbers.
PLUG = [4, 3, 7, 8, 5, 6, 2, 1]
DEFAULT_CHANNELS = [
    {"name": f"Channel {PLUG[i]}", "enabled": True, "visible": True, "color": COLORS[PLUG[i] - 1], "cal": dict(NOCAL)}
    for i in range(8)
]
DEFAULT_PRESETS = [
    {"id": "p1", "name": "Quick check 50 °C", "points": [[0, 25], [10 * M, 50], [25 * M, 50], [35 * M, 25]],
     "repeat": {"on": False, "from": 2, "to": 3, "count": 2}},
    {"id": "p2", "name": "Thermal cycle −40/+85",
     "points": [[0, 25], [30 * M, -40], [90 * M, -40], [150 * M, 85], [210 * M, 85], [270 * M, -40], [300 * M, 25]],
     "repeat": {"on": True, "from": 2, "to": 6, "count": 3}},
    {"id": "p3", "name": "Bake-out 125 °C", "points": [[0, 25], [45 * M, 125], [12 * H + 45 * M, 125], [13 * H + 30 * M, 25]],
     "repeat": {"on": False, "from": 2, "to": 3, "count": 2}},
    {"id": "p4", "name": "Cold soak −65 °C", "points": [[0, 25], [60 * M, -65], [180 * M, -65], [240 * M, 25]],
     "repeat": {"on": False, "from": 2, "to": 3, "count": 2}},
]


class UserError(Exception):
    """A request the operator made that can't be carried out (shown on screen)."""


# ---------------------------------------------------------------- profiles
def expand(p):
    pts, r = p["points"], p.get("repeat") or {}
    out = [list(x) for x in pts]
    if not r.get("on") or int(r.get("count", 1)) < 2:
        return out
    a, b, n = int(r["from"]) - 1, int(r["to"]) - 1, int(r["count"])
    if a < 0 or b >= len(pts) or b <= a:
        return out
    loop = pts[b][0] - pts[a][0]
    out = [list(x) for x in pts[: b + 1]]
    for k in range(1, n):
        out += [[pts[i][0] + k * loop, pts[i][1]] for i in range(a + 1, b + 1)]
    out += [[pts[i][0] + (n - 1) * loop, pts[i][1]] for i in range(b + 1, len(pts))]
    return out


def interp(pts, t):
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t <= t1:
            return v1 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return pts[-1][1]


def validate_preset(p, s):
    try:
        pts = [[float(t), float(v)] for t, v in p["points"]]
    except Exception:
        raise UserError("profile points are malformed")
    if len(pts) < 2:
        raise UserError("profile needs at least 2 points")
    for i, (t, v) in enumerate(pts):
        if not s["minSP"] <= v <= s["maxSP"]:
            raise UserError(f"point {i + 1} temperature {v} is outside the setpoint limits")
        if i and t <= pts[i - 1][0]:
            raise UserError(f"point {i + 1} time must be later than point {i}")
    r = p.get("repeat") or {"on": False, "from": 1, "to": 2, "count": 2}
    if r.get("on") and not (1 <= int(r["from"]) < int(r["to"]) <= len(pts) and int(r["count"]) >= 2):
        raise UserError("repeat range is invalid")
    return {"id": p.get("id"), "name": str(p.get("name", "Profile")), "points": pts, "repeat": r}


# ---------------------------------------------------------------- modbus
def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack("<H", crc)


class ModbusRTU:
    def __init__(self):
        self.ser = None
        self.cfg = None

    def configure(self, port, baud):
        if self.ser and self.cfg == (port, baud):
            return
        self.close()
        self.ser = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=0.4)
        self.cfg = (port, baud)
        log.info("serial port %s opened at %d baud", port, baud)

    def close(self):
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser, self.cfg = None, None

    def _xfer(self, req, n):
        if not self.ser:
            raise IOError("serial port not open")
        time.sleep(0.01)  # inter-frame gap
        self.ser.reset_input_buffer()
        self.ser.write(req + crc16(req))
        resp = self.ser.read(5)
        if len(resp) == 5 and resp[1] & 0x80:
            raise IOError(f"Modbus exception {resp[2]}")
        if n > 5:
            resp += self.ser.read(n - len(resp))
        if len(resp) < n:
            raise IOError("no reply" if not resp else f"short reply ({len(resp)} bytes)")
        if crc16(resp[:-2]) != resp[-2:]:
            raise IOError("bad CRC")
        return resp

    def read(self, addr, reg):
        resp = self._xfer(struct.pack(">BBHH", addr, 3, reg, 1), 7)
        if resp[0] != addr or resp[1] != 3 or resp[2] != 2:
            raise IOError("unexpected reply")
        return struct.unpack(">h", resp[3:5])[0]

    def write(self, addr, reg, value):
        req = struct.pack(">BBHh", addr, 6, reg, value)
        if self._xfer(req, 8)[:6] != req:
            raise IOError("write not acknowledged")


# ---------------------------------------------------------------- config
class Config:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"presets": copy.deepcopy(DEFAULT_PRESETS), "channels": copy.deepcopy(DEFAULT_CHANNELS),
                     "settings": dict(DEFAULT_SETTINGS)}
        try:
            with open(CONFIG_PATH) as f:
                saved = json.load(f)
            for k in ("presets", "channels"):
                if isinstance(saved.get(k), list):
                    self.data[k] = saved[k]
            if isinstance(saved.get("settings"), dict):
                self.data["settings"].update(saved["settings"])
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("could not read %s, using defaults", CONFIG_PATH)

    def get(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def settings(self):
        with self.lock:
            return dict(self.data["settings"])

    def update(self, patch):
        with self.lock:
            for k in ("presets", "channels"):
                if k in patch:
                    if not isinstance(patch[k], list):
                        raise UserError(f"{k} must be a list")
                    self.data[k] = patch[k]
            if "settings" in patch:
                if not isinstance(patch["settings"], dict):
                    raise UserError("settings must be an object")
                patch["settings"].pop("simSpeed", None)
                self.data["settings"].update(patch["settings"])
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, CONFIG_PATH)


# ---------------------------------------------------------------- chamber
class Chamber:
    def __init__(self, cfg):
        self.cfg = cfg
        self.bus = ModbusRTU()
        self.lock = threading.RLock()
        self.started = time.time()
        self.f4 = {"pv": None, "sp": None, "pwrHeat": None, "pwrCool": None, "alarm1": 0, "alarm2": 0,
                   "inErr": 0, "opMode": None, "units": None, "decimals": 1}
        self.last_ok = 0.0
        self.comm = "init"          # init | ok | lost | restored
        self.comm_since = 0.0
        self.last_err = ""
        self.alarm_acked = True
        self._alarm_prev = False
        self.pending_sp = None      # setpoint (°C) waiting to be written
        self._sp_target_raw = None
        self.tc = [None] * 8
        self.hat_ok = False
        self.hist = collections.deque(maxlen=int(HISTORY_SECONDS / SAMPLE_PERIOD))
        self.run = {"status": "idle", "preset": None, "elapsed": 0.0, "startT": 0.0}
        self._polls = 0

    def start(self):
        for fn in (self._f4_loop, self._tc_loop, self._control_loop, self._record_loop):
            threading.Thread(target=fn, daemon=True, name=fn.__name__).start()

    # -- F4 link ---------------------------------------------------------
    def fresh(self):
        s = self.cfg.settings()
        return time.time() - self.last_ok <= max(3.0, 2 * float(s["poll"]) + 1)

    def _f4_loop(self):
        next_poll = 0.0
        while True:
            s = self.cfg.settings()
            try:
                self.bus.configure(s["port"], int(s["baud"]))
                addr = int(s["addr"])
                if self.pending_sp is not None and self.comm != "lost":
                    self._write_sp(addr)
                if time.time() >= next_poll:
                    next_poll = time.time() + float(s["poll"])
                    self._poll(addr)
                    self._mark_ok()
            except Exception as e:  # serial or protocol failure
                self._mark_fail(e, s)
                if isinstance(e, serial.SerialException):
                    self.bus.close()
                next_poll = time.time() + float(s["poll"])
            time.sleep(0.1)

    def _poll(self, addr):
        b = self.bus
        if self._polls % 30 == 0:
            dec = b.read(addr, REG_IN1_DEC)
            units = b.read(addr, REG_UNITS)
            with self.lock:
                self.f4["decimals"], self.f4["units"] = dec, ("C" if units == 1 else "F")
        self._polls += 1
        scale = 10 ** self.f4["decimals"]
        vals = {
            "pv": b.read(addr, REG_PV) / scale,
            "inErr": b.read(addr, REG_IN1_ERR),
            "alarm1": b.read(addr, REG_ALARM1),
            "alarm2": b.read(addr, REG_ALARM2),
            "pwrHeat": b.read(addr, REG_PWR_1A) / 100,   # 2 implied decimals (10000 = 100.00 %)
            "pwrCool": abs(b.read(addr, REG_PWR_1B)) / 100,  # F4 reports cooling power as negative
            "opMode": b.read(addr, REG_OPMODE),
            "sp": b.read(addr, REG_SP1) / scale,
        }
        with self.lock:
            self.f4.update(vals)

    def _mark_ok(self):
        with self.lock:
            self.last_ok = time.time()
            self.last_err = ""
            if self.comm == "lost":
                self.comm = "restored"
                log.warning("F4 communication restored")
            elif self.comm == "init":
                self.comm = "ok"
                log.info("F4 connected: PV %.1f SP %.1f %s", self.f4["pv"], self.f4["sp"], self.f4["units"])
            alarm = bool(self.f4["alarm1"] or self.f4["alarm2"] or self.f4["inErr"])
            if alarm and not self._alarm_prev:
                self.alarm_acked = False
                log.warning("F4 alarm: alarm1=%s alarm2=%s input error=%s",
                            self.f4["alarm1"], self.f4["alarm2"], self.f4["inErr"])
            if not alarm:
                self.alarm_acked = True
            self._alarm_prev = alarm

    def _mark_fail(self, e, s):
        with self.lock:
            if str(e) != self.last_err:
                log.warning("F4 transaction failed: %s", e)
            self.last_err = str(e)
            ref = self.last_ok or self.started
            if self.comm != "lost" and time.time() - ref >= float(s["commTimeout"]):
                self.comm, self.comm_since = "lost", ref
                self.pending_sp = None
                self._sp_target_raw = None
                log.error("F4 NOT RESPONDING (%s): commands suspended", e)
                if self.run["status"] in ("running", "paused"):
                    self.run["status"] = "fault"
                    log.error("profile halted at %.0f s", self.run["elapsed"])

    def _write_sp(self, addr):
        with self.lock:
            val = self.pending_sp
            raw = int(round(val * 10 ** self.f4["decimals"]))
        self.bus.write(addr, REG_SP1, raw)
        with self.lock:
            if self.pending_sp == val:
                self.pending_sp = None
            self.f4["sp"] = raw / 10 ** self.f4["decimals"]

    def _queue_sp(self, value, force=False):
        raw = int(round(value * 10 ** self.f4["decimals"]))
        if not force and raw == self._sp_target_raw:
            return
        self._sp_target_raw = raw
        self.pending_sp = raw / 10 ** self.f4["decimals"]

    # -- thermocouples ---------------------------------------------------
    def _tc_loop(self):
        card = None
        while True:
            try:
                if sm_tc is None:
                    raise RuntimeError("sm_tc library not installed")
                if card is None:
                    card = sm_tc.SMtc(0)
                    for ch in range(1, 9):
                        if card.get_sensor_type(ch) != 7:
                            card.set_sensor_type(ch, 7)  # 7 = type T
                    log.info("thermocouple hat ready, all channels type T")
                vals = []
                for ch in range(1, 9):
                    try:
                        vals.append(card.get_temp(ch))
                    except Exception:
                        vals.append(None)
                with self.lock:
                    self.tc, self.hat_ok = vals, any(v is not None for v in vals)
            except Exception as e:
                log.warning("thermocouple hat error: %s", e)
                card = None
                with self.lock:
                    self.tc, self.hat_ok = [None] * 8, False
                time.sleep(4)
            time.sleep(1)

    # -- profile runner ----------------------------------------------------
    def _control_loop(self):
        last = time.monotonic()
        while True:
            time.sleep(0.5)
            now = time.monotonic()
            dt, last = now - last, now
            with self.lock:
                r = self.run
                if r["status"] != "running" or self.comm == "lost":
                    continue
                exp = r["preset"]["exp"]
                dur = exp[-1][0]
                r["elapsed"] = min(r["elapsed"] + dt, dur)
                self._queue_sp(interp(exp, r["elapsed"]))
                if r["elapsed"] >= dur:
                    r["status"] = "complete"
                    log.info("profile '%s' complete", r["preset"]["name"])
                    s = self.cfg.settings()
                    if s["onStop"] == "ambient":
                        self._queue_sp(float(s["ambient"]), force=True)

    def _record_loop(self):
        while True:
            t0 = time.time()
            with self.lock:
                ok = self.fresh()
                self.hist.append((round(t0, 1), self.f4["pv"] if ok else None, self.f4["sp"] if ok else None,
                                  *self.tc))
            time.sleep(max(0.1, SAMPLE_PERIOD - (time.time() - t0)))

    # -- operator actions --------------------------------------------------
    def _active(self):
        return self.run["status"] in ("running", "paused", "fault")

    def set_setpoint(self, value):
        s = self.cfg.settings()
        with self.lock:
            if self.comm == "lost":
                raise UserError("F4 is not responding")
            if self._active():
                raise UserError("a profile is controlling the setpoint")
            if not s["minSP"] <= value <= s["maxSP"]:
                raise UserError(f"setpoint must be between {s['minSP']} and {s['maxSP']} °C")
            self._queue_sp(value, force=True)
            log.info("operator setpoint %.1f", value)

    def select(self, preset):
        p = validate_preset(preset, self.cfg.settings())
        with self.lock:
            if self._active():
                raise UserError("stop the running profile first")
            p["exp"] = expand(p)
            self.run = {"status": "idle", "preset": p, "elapsed": 0.0, "startT": 0.0}

    def start_run(self):
        with self.lock:
            if not self.run["preset"]:
                raise UserError("no profile selected")
            if self.comm == "lost":
                raise UserError("F4 is not responding")
            if self._active():
                raise UserError("profile already running")
            self.run.update(status="running", elapsed=0.0, startT=time.time())
            self._queue_sp(self.run["preset"]["exp"][0][1], force=True)
            log.info("profile '%s' started", self.run["preset"]["name"])

    def pause_run(self):
        with self.lock:
            if self.run["status"] != "running":
                raise UserError("profile is not running")
            self.run["status"] = "paused"
            log.info("profile paused at %.0f s", self.run["elapsed"])

    def resume_run(self):
        with self.lock:
            if self.run["status"] not in ("paused", "fault"):
                raise UserError("profile is not paused")
            if self.comm == "lost":
                raise UserError("F4 is not responding")
            self.run["status"] = "running"
            self._sp_target_raw = None  # re-assert setpoint on next tick
            log.info("profile resumed at %.0f s", self.run["elapsed"])

    def stop_run(self):
        s = self.cfg.settings()
        with self.lock:
            if not self._active():
                raise UserError("no profile running")
            self.run.update(status="idle", elapsed=0.0)
            if s["onStop"] == "ambient" and self.comm != "lost":
                self._queue_sp(float(s["ambient"]), force=True)
            log.info("profile stopped by operator")

    def ack(self):
        with self.lock:
            if self.comm == "restored":
                self.comm = "ok"
            self.alarm_acked = True

    # -- API views ---------------------------------------------------------
    def state(self):
        with self.lock:
            return {
                "now": time.time(),
                "f4": {**self.f4, "comm": self.comm, "commSince": self.comm_since, "lastOk": self.last_ok,
                       "fresh": self.fresh(), "error": self.last_err, "alarmAcked": self.alarm_acked,
                       "pendingSp": self.pending_sp},
                "tc": list(self.tc),
                "hatOk": self.hat_ok,
                "run": copy.deepcopy(self.run),
            }

    def history(self, since):
        with self.lock:
            rows = []
            for row in reversed(self.hist):
                if row[0] <= since:
                    break
                rows.append(row)
        rows.reverse()
        return {"t": [r[0] for r in rows], "pv": [r[1] for r in rows], "sp": [r[2] for r in rows],
                "tc": [[r[3 + c] for r in rows] for c in range(8)]}


# ---------------------------------------------------------------- HTTP
cfg = Config()
chamber = Chamber(cfg)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=UI_DIR, **kw)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/health":
            return self._json({"ok": True})
        if u.path == "/api/state":
            return self._json(chamber.state())
        if u.path == "/api/history":
            since = float(parse_qs(u.query).get("since", ["0"])[0])
            return self._json(chamber.history(since))
        if u.path == "/api/config":
            return self._json(cfg.get())
        if u.path.startswith("/api/"):
            return self._json({"error": "not found"}, 404)
        return super().do_GET()

    def _handle(self, fn):
        try:
            fn()
            self._json({"ok": True})
        except UserError as e:
            self._json({"error": str(e)}, 400)
        except Exception:
            log.exception("API error on %s", self.path)
            self._json({"error": "internal error"}, 500)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            b = self._body()
        except Exception:
            return self._json({"error": "bad JSON"}, 400)
        actions = {
            "/api/setpoint": lambda: chamber.set_setpoint(float(b["value"])),
            "/api/run/select": lambda: chamber.select(b["preset"]),
            "/api/run/start": chamber.start_run,
            "/api/run/pause": chamber.pause_run,
            "/api/run/resume": chamber.resume_run,
            "/api/run/stop": chamber.stop_run,
            "/api/ack": chamber.ack,
        }
        if path not in actions:
            return self._json({"error": "not found"}, 404)
        self._handle(actions[path])

    def do_PUT(self):
        if urlparse(self.path).path != "/api/config":
            return self._json({"error": "not found"}, 404)
        try:
            b = self._body()
        except Exception:
            return self._json({"error": "bad JSON"}, 400)
        self._handle(lambda: cfg.update(b))


if __name__ == "__main__":
    chamber.start()
    log.info("serving on http://%s:%d", HOST, PORT)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
