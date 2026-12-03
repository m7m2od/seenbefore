"""Replay recorded, labeled metrics through the real agents and print what happened.

shopa.db is replayed as shop-a, then shopb.db as shop-b, into a fresh datapack and a fresh log.
A simulated engineer confirms each incident at the end of its labeled fault (or right after the
verdict, if that comes later) with the answer key from load.py. Unlabeled incidents are dismissed.

  python measure.py              # with memory  -> measure.db
  MEMORY=0 python measure.py     # without      -> measure-nomem.db
"""
import bisect, json, os, re, sqlite3, statistics, time
MEMORY = os.environ.get("MEMORY", "1") != "0"
DB = os.environ.setdefault("OPS_DB", "measure.db" if MEMORY else "measure-nomem.db")
for ext in ("", "-wal", "-shm"):
    if os.path.exists(DB + ext):
        os.remove(DB + ext)
import agents, meko, store
from load import ANSWERS
from shape import agreement, shape_words

COLS = ["ts", "rps", "p95", "err", "cpu", "mem", "dbwait"]
now = [0.0]
store.clock = lambda: now[0]                       # log times = recorded times


def recorded(path):
    db = sqlite3.connect(path)
    rows = [dict(zip(COLS, r)) for r in db.execute("SELECT * FROM metrics ORDER BY ts")]
    return rows, db.execute("SELECT start, end, fault FROM incidents ORDER BY start").fetchall()


def replay(service, path, actions):
    rows, labels = recorded(path)
    ts = [r["ts"] for r in rows]
    owner = {}                                     # label index -> incident id
    t = ts[0] + agents.WINDOW + agents.MIN_BASE
    while t <= min(ts[-1], labels[-1][1] + 60):   # the apps keep recording; stop at the same point
        now[0] = t
        recent = rows[max(0, bisect.bisect_right(ts, t) - 120):bisect.bisect_right(ts, t)]
        before = agents.watch.get(service, {}).get("incident")
        agents.tick(service, recent, t)
        opened = agents.watch[service]["incident"]
        if opened and opened != before:            # a new incident: which labeled fault is it?
            hit = [i for i, (s, e, _) in enumerate(labels) if s <= t <= e + 30 and i not in owner]
            if hit:
                owner[hit[0]] = opened
                store.update(opened, truth=labels[hit[0]][2])
        iid = agents.watch[service]["incident"]
        inc = iid and store.get(iid)
        if inc and inc["status"] == "diagnosed":
            label = next((labels[i] for i, x in owner.items() if x == iid), None)
            if label is None:                      # false alarm: the engineer dismisses it
                store.update(iid, status="noise", resolved=t)
                store.step(inc["conversation"], "engineer", "dismissed", "No real fault: dismissed as noise.")
            elif t >= label[1]:
                cause, fix = ANSWERS[label[2]]
                actions[iid] = agents.learn(iid, cause, fix, "simulated engineer")
        t += 5
    return labels, owner


def cost(conv):
    return store.db().execute("SELECT COUNT(*) FILTER (WHERE kind='llm' AND ok=1), COALESCE(SUM(tokens_in),0),"
                              " COALESCE(SUM(tokens_out),0), COALESCE(SUM(ms),0), COALESCE(SUM(cost),0)"
                              " FROM log WHERE conversation=? AND kind IN ('llm','meko')", (conv,)).fetchone()


def main():
    t0 = time.time()
    pack = agents.setup(f"seenbefore-measure-{int(t0)}")
    print(f"datapack {pack}   log {DB}   memory {'on' if MEMORY else 'off'}\n")
    actions, delays, labeled = {}, [], 0
    for service, path in (("shop-a", "shopa.db"), ("shop-b", "shopb.db")):
        labels, owner = replay(service, path, actions)
        labeled += len(labels)
        delays += [store.get(iid)["opened"] - labels[i][0] for i, iid in owner.items()]
    incs = store.db().execute("SELECT * FROM incidents ORDER BY id").fetchall()

    print("id service truth        tier       verdict cause              ok match  tok_in tok_out    ms  memory")
    seen, groups = {}, {}
    for inc in incs:
        if not inc["verdict"]:
            print(f"{inc['id']:2} {inc['service']} {str(inc['truth']):12} status={inc['status']} codes={inc['codes']}")
            continue
        v = json.loads(inc["verdict"])
        calls, tin, tout, ms, _ = cost(inc["conversation"])
        best = v["candidates"][0]["match"] if v["candidates"] else 0
        act = actions.get(inc["id"], "-")
        mem = "promoted" if "promoted" in act else "new" if "new memory" in act else "reused" if "reused" in act else "-"
        wanted = re.search(r"tier (\w+) needed", v["reason"])
        tier = f"fb/{wanted[1]}" if v["tier"] == "fallback" and wanted else v["tier"]
        print(f"{inc['id']:2} {inc['service']} {str(inc['truth']):12} {tier:10} {v['cause'][:26]:26} "
              f"{inc['correct'] if inc['correct'] is not None else '-'}  {best:.2f} {tin:7} {tout:7} {ms:5.0f}  {mem}")
        if inc["truth"]:
            cause = ANSWERS[inc["truth"]][0]
            where = seen.setdefault(cause, set())
            g = ("a first time anywhere" if not where else
                 ("b repeat on shop-a" if inc["service"] == "shop-a" else "d repeat on shop-b") if inc["service"] in where
                 else "c first on shop-b, known on shop-a")
            where.add(inc["service"])
            groups.setdefault(g, []).append((inc, v, calls, tin + tout, ms))

    found = [i for i in incs if i["truth"]]
    print(f"\nWATCHER: detected {len(found)}/{labeled} labeled faults; delay median {statistics.median(delays):.0f} s, "
          f"worst {max(delays):.0f} s; false alarms {sum(1 for i in incs if not i['truth'])}; "
          f"noise {sum(1 for i in incs if i['status'] == 'noise')}")
    print("delays per incident:", [round(d) for d in sorted(delays)])

    print("\nBY GROUP           n  correct  exact similar new fallback  llm_calls  mean_tokens  mean_ms")
    for g in sorted(groups) + ["all"]:
        xs = groups[g] if g != "all" else [x for v in groups.values() for x in v]
        tiers = [x[1]["tier"] for x in xs]
        print(f"{g[:36]:36} {len(xs):2} {sum(x[0]['correct'] or 0 for x in xs):5}  "
              + " ".join(f"{tiers.count(t):5}" for t in ("exact", "similar", "new", "fallback"))
              + f"  {sum(x[2] for x in xs):8}  {statistics.mean(x[3] for x in xs):10.0f}  {statistics.mean(x[4] for x in xs):7.0f}")

    tot = store.db().execute("SELECT COUNT(*) FILTER (WHERE ok=1), COUNT(*) FILTER (WHERE ok=0), SUM(tokens_in),"
                             " SUM(tokens_out), SUM(cost) FROM log WHERE kind='llm'").fetchone()
    print(f"\nTOTAL LLM: {tot[0]} ok calls, {tot[1]} failed, {tot[2] or 0} tokens in, {tot[3] or 0} out, ${tot[4] or 0:.4f}")
    m = meko.call("datapack_metrics", datapack_id=pack, conversation_id=meko.conversation())
    print("Meko datapack_metrics:", json.dumps({k: m.get(k) for k in ("context_efficiency", "context_size", "searches")}))
    leak = [f for f in ANSWERS if store.db().execute(
        "SELECT COUNT(*) FROM log WHERE kind != 'step' AND instr(input, ?) > 0", (f,)).fetchone()[0]]
    print("fault names found in any Meko/LLM input:", leak or "none")
    self_hits = sum(c["incident"] == i["id"] and c["service"] == i["service"]
                    for i in incs if i["verdict"] for c in json.loads(i["verdict"])["candidates"])
    print("candidates that were the incident's own memory:", self_hits)
    ms = [r[0] for r in store.db().execute("SELECT ms FROM log WHERE name='context_search'")]
    print(f"Meko context_search: {len(ms)} calls, median {statistics.median(ms):.0f} ms, worst {max(ms):.0f} ms")

    # Thresholds: match between every pair of labeled incidents, at several diagnosis delays.
    print("\nPAIRS (j looks up an earlier i): match = agreement(j, i) / agreement(j, j)")
    raw = {s: recorded(p)[0] for s, p in (("shop-a", "shopa.db"), ("shop-b", "shopb.db"))}
    for after in (10, 15, 20, 25, 30):
        codes = []
        for i in found:
            base = json.loads(i["rows"])["baseline"]
            win = [r for r in raw[i["service"]] if i["opened"] - agents.LEAD <= r["ts"] <= i["opened"] + after]
            codes.append((i["truth"], shape_words(base, win)))
        same, diff = [], []
        for j in range(len(codes)):
            for i in range(j):
                m = agreement(codes[j][1], codes[i][1]) / agreement(codes[j][1], codes[j][1])
                (same if codes[i][0] == codes[j][0] else diff).append(m)
        cut = lambda xs, c: sum(x >= c for x in xs)
        print(f"diagnose after {after:2} s: same-cause pairs {len(same)}: =1.0 {cut(same, 1)}, >=0.8 {cut(same, .8)}, "
              f">=0.6 {cut(same, .6)}, >=0.4 {cut(same, .4)} | different-cause pairs {len(diff)}: =1.0 {cut(diff, 1)}, "
              f">=0.8 {cut(diff, .8)}, >=0.6 {cut(diff, .6)}, >=0.4 {cut(diff, .4)}")
    print(f"\nreplay took {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
