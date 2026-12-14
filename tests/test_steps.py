"""Unit tests for step profiles: expansion, validation and the runner (Chamber._tick).

Run from the repo root:  python -m unittest discover -s tests
pyserial and the hat library are stubbed, so no hardware or pip installs are needed.
"""
import copy
import os
import sys
import time
import types
import unittest

sys.modules.setdefault("serial", types.SimpleNamespace(SerialException=IOError, Serial=None))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import server  # noqa: E402

M = 60
SETTINGS = dict(server.DEFAULT_SETTINGS)


def preset(steps, repeat=None):
    return {"id": "t", "name": "test", "kind": "step",
            "steps": [{"dur": d, "temp": t, "wait": w} for d, t, w in steps],
            "repeat": repeat or {"on": False, "from": 1, "to": 1, "count": 2}}


class FakeConfig:
    def __init__(self, **over):
        self.s = dict(SETTINGS, **over)

    def settings(self):
        return dict(self.s)


def chamber(**settings):
    c = server.Chamber(FakeConfig(**settings))
    c.comm = "ok"
    c.f4["pv"] = 25.0
    return c


def tick(c, seconds, step=0.5, pv=None):
    """Run the profile for `seconds`, keeping the F4 link fresh. pv may be a callable of the setpoint."""
    for _ in range(int(round(seconds / step))):
        c.last_ok = time.time()
        if pv is not None:
            c.f4["pv"] = pv(c.pending_sp if c.pending_sp is not None else c.f4["sp"]) if callable(pv) else pv
        if c.pending_sp is not None:  # pretend the F4 accepted the write
            c.f4["sp"], c.pending_sp = c.pending_sp, None
        c._tick(step)


class Expand(unittest.TestCase):
    def test_no_repeat(self):
        x = server.expand_steps(preset([(60, 30, False), (120, 100, True)]))
        self.assertEqual([(s["dur"], s["temp"], s["wait"], s["n"], s["cyc"]) for s in x],
                         [(60, 30, False, 1, 0), (120, 100, True, 2, 0)])

    def test_repeat_block(self):
        p = preset([(60, 25, False), (60, 80, False), (60, -40, False), (60, 25, False)],
                   {"on": True, "from": 2, "to": 3, "count": 3})
        x = server.expand_steps(p)
        self.assertEqual([s["temp"] for s in x], [25, 80, -40, 80, -40, 80, -40, 25])
        self.assertEqual([s["cyc"] for s in x], [0, 1, 1, 2, 2, 3, 3, 0])

    def test_single_step_loop(self):
        x = server.expand_steps(preset([(60, 30, False), (60, 50, False)], {"on": True, "from": 2, "to": 2, "count": 3}))
        self.assertEqual([s["temp"] for s in x], [30, 50, 50, 50])


class Validate(unittest.TestCase):
    def test_ok(self):
        p = server.validate_preset(preset([(1200, 30, False), (2400, 100, True)]), SETTINGS)
        self.assertEqual(p["kind"], "step")
        self.assertEqual(len(p["steps"]), 2)

    def test_rejects(self):
        bad = [
            preset([]),                                   # no steps
            preset([(30, 25, False)]),                    # shorter than 1 min
            preset([(60, 500, False)]),                   # above maxSP
            preset([(60, 25, False)], {"on": True, "from": 1, "to": 2, "count": 2}),  # loop past the end
            preset([(60, 25, False), (60, 30, False)], {"on": True, "from": 1, "to": 2, "count": 1}),
            {"name": "old ramp", "points": [[0, 25], [600, 50]]},
        ]
        for p in bad:
            with self.assertRaises(server.UserError, msg=str(p)):
                server.validate_preset(p, SETTINGS)


class Runner(unittest.TestCase):
    def load(self, c, p):
        c.select(p)
        c.start_run()

    def test_steps_without_wait(self):
        c = chamber()
        self.load(c, preset([(10 * M, 30, False), (5 * M, 100, False)]))
        self.assertEqual(c.pending_sp, 30)
        tick(c, 10 * M - 1)
        self.assertEqual(c.run["stepIdx"], 0)
        tick(c, 1)
        self.assertEqual((c.run["stepIdx"], c.f4["sp"] if c.pending_sp is None else c.pending_sp), (1, 100))
        tick(c, 5 * M)
        self.assertEqual(c.run["status"], "complete")

    def test_wait_for_arrival(self):
        c = chamber(arriveBand=2.0)
        self.load(c, preset([(5 * M, 100, True), (5 * M, 30, False)]))
        self.assertEqual(c.run["phase"], "waiting")
        tick(c, 20 * M, pv=50.0)              # far away: timer must not run
        self.assertEqual((c.run["phase"], c.run["stepElapsed"]), ("waiting", 0.0))
        tick(c, 1, pv=98.5)                   # inside ±2: arrived
        self.assertEqual(c.run["phase"], "soaking")
        tick(c, 3 * M, pv=90.0)               # drifting out later does not stop the timer
        self.assertAlmostEqual(c.run["stepElapsed"], 3 * M + 0.5, delta=1)
        tick(c, 2 * M, pv=100.0)
        self.assertEqual(c.run["stepIdx"], 1)

    def test_stale_pv_does_not_count_as_arrived(self):
        c = chamber()
        self.load(c, preset([(5 * M, 100, True)]))
        c.f4["pv"] = 100.0
        c.last_ok = time.time() - 60          # F4 data is stale
        c._tick(0.5)
        self.assertEqual(c.run["phase"], "waiting")

    def test_arrival_timeout_warns_but_keeps_waiting(self):
        c = chamber(arriveTimeout=10)
        self.load(c, preset([(5 * M, 100, True)]))
        tick(c, 10 * M - 1, pv=50.0)
        self.assertFalse(c.run["arriveLate"])
        tick(c, 1, pv=50.0)
        self.assertTrue(c.run["arriveLate"])
        self.assertFalse(c.run["arriveAcked"])
        self.assertEqual((c.run["status"], c.run["phase"]), ("running", "waiting"))
        c.ack()
        self.assertTrue(c.run["arriveAcked"])
        tick(c, 1, pv=100.0)
        self.assertFalse(c.run["arriveLate"])

    def test_timeout_zero_is_off(self):
        c = chamber(arriveTimeout=0)
        self.load(c, preset([(5 * M, 100, True)]))
        tick(c, 600 * M, step=30, pv=50.0)
        self.assertFalse(c.run["arriveLate"])

    def test_pause_freezes_timers(self):
        c = chamber()
        self.load(c, preset([(10 * M, 30, False)]))
        tick(c, 2 * M)
        c.pause_run()
        tick(c, 30 * M)
        self.assertAlmostEqual(c.run["stepElapsed"], 2 * M, delta=1)
        c.resume_run()
        self.assertEqual(c.pending_sp, 30)   # setpoint re-asserted on resume
        tick(c, 8 * M)
        self.assertEqual(c.run["status"], "complete")

    def test_repeat_runs_all_cycles(self):
        c = chamber()
        self.load(c, preset([(M, 25, False), (M, 80, False)], {"on": True, "from": 1, "to": 2, "count": 3}))
        seen = []
        for _ in range(6 * M * 2):           # 6 one-minute steps, 0.5 s ticks
            tick(c, 0.5)
            sp = c.f4["sp"]
            if not seen or seen[-1] != sp:
                seen.append(sp)
        self.assertEqual(seen[:6], [25, 80, 25, 80, 25, 80])
        tick(c, 2 * M)
        self.assertEqual(c.run["status"], "complete")

    def test_complete_go_to_ambient(self):
        c = chamber(onStop="ambient", ambient=22)
        self.load(c, preset([(M, 60, False)]))
        tick(c, M + 1)
        self.assertEqual(c.run["status"], "complete")
        self.assertEqual(c.f4["sp"], 22)

    def test_clear_and_guards(self):
        c = chamber()
        p = preset([(M, 30, False)])
        self.load(c, p)
        with self.assertRaises(server.UserError):
            c.clear_run()                    # can't unload while running
        c.stop_run()
        self.assertEqual(c.run["status"], "idle")
        self.assertIsNotNone(c.run["preset"])
        c.clear_run()
        self.assertIsNone(c.run["preset"])
        with self.assertRaises(server.UserError):
            c.start_run()

    def test_comm_loss_halts(self):
        c = chamber(commTimeout=6)
        self.load(c, preset([(10 * M, 30, False)]))
        tick(c, M)
        c.last_ok = time.time() - 10
        c._mark_fail(IOError("no reply"), c.cfg.settings())
        self.assertEqual(c.run["status"], "fault")
        before = c.run["stepElapsed"]
        c._tick(5)
        self.assertEqual(c.run["stepElapsed"], before)


class Migration(unittest.TestCase):
    def test_old_presets_removed(self):
        cfg = server.Config.__new__(server.Config)
        cfg.data = {"presets": [{"id": "a", "name": "Range Cycle", "points": [[0, 25], [60, 30]]}]}
        self.assertTrue(cfg._migrate_presets())
        self.assertEqual(cfg.data["presets"], server.DEFAULT_PRESETS)
        self.assertFalse(cfg._migrate_presets())

    def test_step_presets_kept(self):
        cfg = server.Config.__new__(server.Config)
        keep = preset([(60, 30, False)])
        cfg.data = {"presets": [copy.deepcopy(keep), {"id": "b", "points": [[0, 1], [2, 3]]}]}
        cfg._migrate_presets()
        self.assertEqual(cfg.data["presets"], [keep])


class SettingsReadOnly(unittest.TestCase):
    def test_update_ignores_settings(self):
        cfg = server.Config.__new__(server.Config)
        cfg.lock = server.threading.RLock()
        cfg._write = lambda: None
        cfg.data = {"presets": [], "channels": [], "settings": dict(SETTINGS)}
        keep = preset([(60, 30, False)])
        with self.assertLogs("chamber", "WARNING"):
            cfg.update({"presets": [keep], "settings": {"maxSP": 999, "ambient": 50}})
        self.assertEqual(cfg.data["settings"], SETTINGS)    # unchanged
        self.assertEqual(cfg.data["presets"], [keep])        # the rest still saves


if __name__ == "__main__":
    unittest.main()
