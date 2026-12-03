"""Does Meko find the right past incident? One number per word style.

For every labeled incident: describe its shape, save all of them in a fresh Meko datapack,
then search with each one and check if the best OTHER hit is the same fault.

  python eval.py metrics.db
"""
import json, sqlite3, subprocess, sys, time, urllib.request
import meko
from shape import agreement, shape_words, sentence

MEKO = "http://127.0.0.1:7777/api/v1"
TOKEN = subprocess.run(["meko", "token"], capture_output=True, text=True).stdout.strip()


def rest(path, body):
    req = urllib.request.Request(MEKO + path, json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))["data"]


def incidents(db_path):
    """Yield (fault, codes) for every labeled incident."""
    db = sqlite3.connect(db_path)
    cols = ["ts", "rps", "p95", "err", "cpu", "mem", "dbwait"]
    rows = [dict(zip(cols, r)) for r in db.execute("SELECT * FROM metrics ORDER BY ts")]
    for start, end, fault, _ in db.execute("SELECT * FROM incidents ORDER BY start"):
        before = [r for r in rows if start - 30 <= r["ts"] < start]
        window = [r for r in rows if start <= r["ts"] < end + 30]   # fault + 30 s of recovery
        yield fault, shape_words(before, window)


def score(cases, render):
    """Save every case with Meko, search with each; return (hits, total, misses)."""
    pack = rest("/datapacks", {"name": f"eval-{render.__name__}-{int(time.time())}"})["datapack_id"]
    ids = {}
    for i, (fault, codes) in enumerate(cases):
        saved = rest(f"/datapacks/{pack}/memories", {"text": f"incident {i}: {render(codes)}"})
        ids[saved["results"][0]["id"]] = fault
    time.sleep(2)
    hits, misses = 0, []
    for i, (fault, codes) in enumerate(cases):
        found = rest(f"/datapacks/{pack}/search", {"query": render(codes), "limit": 5, "force_source": "memory"})
        others = [m for m in found["results"]["memory"] if not m["memory"].startswith(f"incident {i}:")]
        best = ids.get(others[0]["id"]) if others else None
        hits += best == fault
        if best != fault:
            misses.append((fault, best))
    return hits, len(cases), misses


def rerank(cases):
    """Sentences in Meko, codes kept beside them. Rerank Meko's top 5 by agreement; also rerank all."""
    pack = meko.datapack(f"eval-rerank-{int(time.time())}")
    ids, codes_of = [], {}                         # memory ids in incident order; memory id -> codes
    for i, (fault, codes) in enumerate(cases):
        saved = meko.call("memory_add", datapack_id=pack, conversation_id=meko.conversation(),
                          messages=[{"role": "user", "content": f"incident {i}: {sentence(codes)}"}],
                          metadata={"codes": codes})
        ids.append(saved["results"][0]["id"])
        codes_of[ids[-1]] = codes
    fault_of = {m: fault for m, (fault, _) in zip(ids, cases)}
    time.sleep(2)
    before, after, in_top5, alone, rows = 0, 0, 0, 0, []
    for i, (fault, codes) in enumerate(cases):
        found = rest(f"/datapacks/{pack}/search", {"query": sentence(codes), "limit": 6, "force_source": "memory"})
        top5 = [m["id"] for m in found["results"]["memory"] if m["id"] != ids[i]][:5]
        by_agreement = lambda m: -agreement(codes, codes_of[m])
        new = sorted(top5, key=by_agreement)       # sorted() is stable: ties keep Meko's order
        best_all = sorted((m for m in ids if m != ids[i]), key=by_agreement)[0]   # ties: earliest incident
        got = [fault_of.get(x[0]) if x else None for x in (top5, new)]
        before += got[0] == fault
        after += got[1] == fault
        in_top5 += fault in [fault_of[m] for m in top5]
        alone += fault_of[best_all] == fault
        rows.append((i, fault, got[0], got[1], fault_of[best_all]))
    return before, after, in_top5, alone, rows


def codes(c):
    return c


if __name__ == "__main__":
    cases = list(incidents(sys.argv[1]))
    for fault, c in cases:
        print(f"{fault:12} {c}")
    for render in (codes, sentence):
        hits, total, misses = score(cases, render)
        print(f"\n{render.__name__:9} top-1: {hits}/{total}   misses (truth, got): {misses}")
    before, after, in_top5, alone, rows = rerank(cases)
    n = len(cases)
    print(f"\nMeko top-1: {before}/{n}   after rerank: {after}/{n}   right answer in Meko top 5: {in_top5}/{n}"
          f"   rerank over all, no Meko: {alone}/{n}")
    for i, fault, *got in rows:
        if got.count(fault) < 3:                 # any of the three wrong
            print(f"  incident {i:2} {fault:12} Meko: {got[0]}  rerank: {got[1]}  rerank-all: {got[2]}")
