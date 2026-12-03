"""Write docs/replay.js for the public page: six recorded incidents and every number the page shows.

  measure.db, measure-nomem.db (logged replays) + shopa.db, shopb.db (recorded metrics) -> docs/replay.js

  uv run --python 3.12 --no-project python export.py
"""
import glob, json, os, re, sqlite3, statistics
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
SHOWN = [1, 2, 9, 17, 8, 13]                  # the replay order: it learns from a correction, then reuses it
NAMES = {1: "First time: reads the runbook", 2: "A miss, corrected by the engineer",
         9: "Same shape again: from memory", 17: "Other service: learned on shop-a",
         8: "Close shape: model + 3 memories", 13: "Mixed shape: says it does not know"}
METRICS = ["p95", "err", "cpu", "mem", "dbwait"]
SHOPS = {"shop-a": "shopa.db", "shop-b": "shopb.db"}


def open_db(name):
    db = sqlite3.connect(os.path.join(HERE, name))
    db.row_factory = sqlite3.Row
    return db


def cost(db, conv):
    """Model calls, tokens and ms of all Meko and model calls in one incident's conversation (as measure.py)."""
    return db.execute("SELECT COUNT(*) FILTER (WHERE kind='llm' AND ok=1) calls, COALESCE(SUM(tokens_in+tokens_out),0) tokens,"
                      " COALESCE(SUM(ms),0) ms, COALESCE(SUM(cost),0) usd FROM log WHERE conversation=?"
                      " AND kind IN ('llm','meko')", (conv,)).fetchone()


def run(db):
    """The numbers of one replay, as measure.py prints them."""
    incs = db.execute("SELECT * FROM incidents WHERE truth IS NOT NULL ORDER BY id").fetchall()
    tiers = [json.loads(i["verdict"])["tier"] for i in incs]
    exact_ms = [cost(db, i["conversation"])["ms"] for i, t in zip(incs, tiers) if t == "exact"] or [0]
    llm = db.execute("SELECT COUNT(*), SUM(tokens_in), SUM(tokens_out), SUM(cost) FROM log WHERE kind='llm' AND ok=1").fetchone()
    return {"n": len(incs), "right": sum(i["correct"] for i in incs), "exact": tiers.count("exact"),
            "unknown": sum(json.loads(i["verdict"])["cause"] == "unknown" for i in incs),
            "wrong": sum(not i["correct"] and json.loads(i["verdict"])["cause"] != "unknown" for i in incs),
            "calls": llm[0], "tokens_in": llm[1], "tokens_out": llm[2], "tokens": llm[1] + llm[2], "usd": round(llm[3], 4),
            "mean_tokens": round(statistics.mean(cost(db, i["conversation"])["tokens"] for i in incs)),
            "mean_ms": round(statistics.mean(cost(db, i["conversation"])["ms"] for i in incs)),
            "exact_ms": [round(min(exact_ms)), round(max(exact_ms))]}


def groups(db):
    """The run 6 table: first time a cause is seen, repeats on shop-a, first on shop-b, repeats on shop-b."""
    seen, out = {}, {}
    for i in db.execute("SELECT * FROM incidents WHERE truth IS NOT NULL ORDER BY id"):
        where = seen.setdefault(i["cause"], set())
        g = "a" if not where else ("b" if i["service"] == "shop-a" else "d") if i["service"] in where else "c"
        where.add(i["service"])
        out.setdefault(g, []).append((i, cost(db, i["conversation"])))
    return {g: {"n": len(xs), "right": sum(i["correct"] for i, _ in xs),
                "exact": sum(json.loads(i["verdict"])["tier"] == "exact" for i, _ in xs),
                "calls": sum(c["calls"] for _, c in xs), "mean_tokens": round(statistics.mean(c["tokens"] for _, c in xs)),
                "mean_ms": round(statistics.mean(c["ms"] for _, c in xs))} for g, xs in sorted(out.items())}


def story(db, iid):
    """One incident: metric traces from 45 s before it opened (60 s would show the tail of the fault
    before it, 40 s of normal earlier) to 5 s after the verdict, the verdict, what the engineer said and what was learned."""
    i = db.execute("SELECT * FROM incidents WHERE id=?", (iid,)).fetchone()
    v = json.loads(i["verdict"])
    shop = open_db(SHOPS[i["service"]])
    rows = shop.execute("SELECT ts, " + ", ".join(METRICS) + " FROM metrics WHERE ts BETWEEN ? AND ? ORDER BY ts",
                        (i["opened"] - 45, i["diagnosed"] + 5)).fetchall()
    fault = shop.execute("SELECT start, end FROM incidents WHERE fault=? AND start <= ? AND end + 30 >= ?",
                         (i["truth"], i["opened"], i["opened"])).fetchone()
    reason = v["reason"]
    # The model sometimes names a memory by the first 8 characters of its id ("shop-a (d3b0551a)").
    # Say which incident that memory stands for instead. Nothing else in the recorded text changes.
    for c in v["candidates"]:
        reason = reason.replace(c["id"][:8], f"incident {c['incident']}")
    learned = db.execute("SELECT output FROM log WHERE conversation=? AND name='learned'", (i["conversation"],)).fetchone()[0]
    t0 = rows[0]["ts"]
    return {"id": iid, "name": NAMES[iid], "service": i["service"], "truth": i["truth"],
            "t0": t0, "opened": i["opened"] - t0, "diagnosed": i["diagnosed"] - t0,
            "fault": [fault[0] - t0, fault[1] - t0],
            "series": {m: [round(r[m], 3) for r in rows] for m in METRICS}, "ts": [round(r["ts"] - t0, 1) for r in rows],
            "codes": i["codes"], "sentence": i["sentence"], "tier": v["tier"], "cause": v["cause"], "fix": v["fix"],
            "reason": reason, "confidence": v["confidence"],
            "candidates": [{k: c[k] for k in ("match", "cause", "service", "incident", "collective")} for c in v["candidates"][:3]],
            "engineer": i["cause"], "correct": i["correct"],
            "cost": {k: round(v, 6) for k, v in dict(cost(db, i["conversation"])).items()},   # all Meko and model calls, as measure.py
            "learned": "new" if "saved new memory" in learned else "known" if "reused memory" in learned else "none",
            "promoted": "promoted" in learned}


def main():
    db, nomem = open_db("measure.db"), open_db("measure-nomem.db")
    labeled = sum(open_db(f).execute("SELECT COUNT(*) FROM incidents").fetchone()[0] for f in SHOPS.values())
    delays = []
    for svc, f in SHOPS.items():
        labels = open_db(f).execute("SELECT start, fault FROM incidents").fetchall()
        for i in db.execute("SELECT opened, truth FROM incidents WHERE service=? AND truth IS NOT NULL", (svc,)):
            delays.append(min(i["opened"] - s for s, fault in labels if fault == i["truth"] and s <= i["opened"]))
    truths = Counter(r[0] for r in db.execute("SELECT truth FROM incidents WHERE truth IS NOT NULL"))
    tools = dict(db.execute("SELECT name, COUNT(*) FROM log WHERE kind='meko' GROUP BY name").fetchall())
    py = sum(len(open(p).read().splitlines()) for p in glob.glob(os.path.join(HERE, "*.py")))
    sb = {
        "incidents": [story(db, i) for i in SHOWN],
        "watcher": {"labeled": labeled, "detected": len(delays), "median_delay": round(statistics.median(delays)),
                    "worst_delay": round(max(delays))},
        "memory": run(db), "nomemory": run(nomem), "groups": groups(db),
        "repeats": {k: sum(g[k] for x, g in groups(db).items() if x != "a") for k in ("n", "exact")},
        "most_common": {"right": max(truths.values()), "n": sum(truths.values()), "causes": len(truths)},
        "meko": {k: tools.get(k, 0) for k in ("context_search", "memory_add", "memory_promote", "conversation_create",
                                               "conversation_add_message", "artifact_put", "knowledgebase_upload_file")},
        "python_lines": py,
    }
    os.makedirs(os.path.join(HERE, "docs"), exist_ok=True)
    with open(os.path.join(HERE, "docs", "replay.js"), "w") as f:
        f.write("// Built by export.py from measure.db, measure-nomem.db, shopa.db and shopb.db. Do not edit.\n")
        f.write("window.SB = " + json.dumps(sb, separators=(",", ":")) + ";\n")
    print(json.dumps({k: v for k, v in sb.items() if k != "incidents"}, indent=1))
    for s in sb["incidents"]:
        print(s["id"], s["service"], s["truth"], s["tier"], s["cause"], "| engineer:", s["engineer"], s["learned"],
              s["promoted"], dict(s["cost"]), len(s["ts"]), "points")


if __name__ == "__main__":
    main()
