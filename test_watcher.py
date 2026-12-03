"""Replay the recorded metrics of both shops through the real watcher (agents.tick) and count what it opens.
Meko and the model are stubbed, so this needs no server and no key. Run: python test_watcher.py

  shopa.db, shopb.db (1 row per second, 15 labeled faults each) -> tick every 5 s -> which faults opened an incident
"""
import bisect, os, sqlite3, statistics, tempfile
os.environ["OPS_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")     # a throwaway log
os.environ.setdefault("MEKO_TOKEN", "none")                             # meko.py asks the `meko` program for it otherwise
import agents, store

now = [0.0]
store.clock = lambda: now[0]
agents.pack = "none"
agents.meko.call = lambda name, **kw: {"id": f"conversation-{now[0]}"}                                  # no Meko
agents.investigate = lambda inc: {"tier": "none", "cause": "unknown", "candidates": [], "reason": ""}   # no model
COLS = ["ts", "rps", "p95", "err", "cpu", "mem", "dbwait"]

for service, path in (("shop-a", "shopa.db"), ("shop-b", "shopb.db")):
    db = sqlite3.connect(path)
    rows = [dict(zip(COLS, r)) for r in db.execute("SELECT * FROM metrics ORDER BY ts")]
    labels = db.execute("SELECT start, end FROM incidents ORDER BY start").fetchall()
    ts = [r["ts"] for r in rows]
    found, false = {}, 0                            # found: label index -> incident id
    t = ts[0] + agents.WINDOW + agents.MIN_BASE
    while t <= ts[-1]:
        now[0] = t
        before = agents.watch.get(service, {}).get("incident")
        agents.tick(service, rows[max(0, bisect.bisect_right(ts, t) - 120):bisect.bisect_right(ts, t)], t)
        iid = agents.watch[service]["incident"]
        if iid and iid != before:                   # a new incident: which labeled fault is it?
            hit = [i for i, (start, end) in enumerate(labels) if start <= t <= end + 30 and i not in found]
            if hit:
                found[hit[0]] = iid
            else:
                false += 1
        if iid and store.get(iid)["status"] == "diagnosed":     # the engineer confirms when the fault ends
            end = next((labels[i][1] for i, x in found.items() if x == iid), t)
            if t >= end:
                store.update(iid, status="resolved", resolved=t)
        t += 5
    delays = sorted(store.get(iid)["opened"] - labels[i][0] for i, iid in found.items())
    noise = sum(store.get(iid)["status"] == "noise" for iid in found.values())
    print(f"{service}: found {len(found)}/{len(labels)} faults, delay median {statistics.median(delays):.0f} s, "
          f"worst {delays[-1]:.0f} s, false alarms {false}, real faults closed as noise {noise}")
    assert len(found) == len(labels) and false == 0 and noise == 0 and delays[-1] <= 30

print("watcher test passes")
