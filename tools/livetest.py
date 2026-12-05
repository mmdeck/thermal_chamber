"""Live step-profile test against the running backend on the Pi (python3 livetest.py).

Runs a short step profile through the API and prints the chamber every 30 s:
10 min @ 25 °C (wait for arrival), then 10 min @ 18 °C.
"""
import json, time, urllib.request
B = "http://127.0.0.1:8080/api/"
def get(p): return json.load(urllib.request.urlopen(B + p))
def post(p, body):
    r = urllib.request.Request(B + p, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try: return json.load(urllib.request.urlopen(r))
    except urllib.error.HTTPError as e: return json.load(e)
M = 60
preset = {"id": "livetest", "name": "Live test 25/18 °C steps", "kind": "step",
          "steps": [{"dur": 10*M, "temp": 25, "wait": True}, {"dur": 10*M, "temp": 18, "wait": False}],
          "repeat": {"on": False, "from": 1, "to": 1, "count": 2}}
print("select", post("run/select", {"preset": preset}), "start", post("run/start", {}), flush=True)
cfg = get("config"); P = [4, 3, 7, 8, 5, 6, 2, 1]
inside = [i for i in range(8) if P[i] in (5, 6, 7, 8)]
print(" min  elapsed status   step phase    soak   SP_F4   PV   heat  cool | " + " ".join(f"CH{P[i]}" for i in inside), flush=True)
t0 = time.time()
while True:
    st = get("state"); f, r = st["f4"], st["run"]
    tcs = []
    for i in inside:
        c = cfg["channels"][i]["cal"]; v = st["tc"][i]
        tcs.append("  -- " if v is None else f"{v*c['gain']+c['offset']:5.1f}")
    print(f"{(time.time()-t0)/60:4.1f} {r['elapsed']:7.0f} {r['status']:8s} {r['stepIdx']+1:4d} {r['phase']:8s} {r['stepElapsed']:5.0f} "
          f"{f['sp']:6.1f} {f['pv']:6.1f} {f['pwrHeat']:5.0f} {f['pwrCool']:5.0f} | {' '.join(tcs)}  comm={f['comm']}", flush=True)
    if r["status"] in ("complete", "idle", "fault") or time.time() - t0 > 60*M: break
    time.sleep(30)
print("done:", r["status"], flush=True)
