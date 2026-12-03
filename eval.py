"""Does Meko find the right past incident? One number per word style.

For every labeled incident: describe its shape, save all of them in a fresh Meko datapack,
then search with each one and check if the best OTHER hit is the same fault.

  python eval.py metrics.db
"""
import json, sqlite3, subprocess, sys, time, urllib.request
from shape import shape_words, sentence

MEKO = "http://127.0.0.1:7777/api/v1"
TOKEN = subprocess.run(["meko", "token"], capture_output=True, text=True).stdout.strip()


def meko(path, body):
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
    pack = meko("/datapacks", {"name": f"eval-{render.__name__}-{int(time.time())}"})["datapack_id"]
    ids = {}
    for i, (fault, codes) in enumerate(cases):
        saved = meko(f"/datapacks/{pack}/memories", {"text": f"incident {i}: {render(codes)}"})
        ids[saved["results"][0]["id"]] = fault
    time.sleep(2)
    hits, misses = 0, []
    for i, (fault, codes) in enumerate(cases):
        found = meko(f"/datapacks/{pack}/search", {"query": render(codes), "limit": 5, "force_source": "memory"})
        others = [m for m in found["results"]["memory"] if not m["memory"].startswith(f"incident {i}:")]
        best = ids.get(others[0]["id"]) if others else None
        hits += best == fault
        if best != fault:
            misses.append((fault, best))
    return hits, len(cases), misses


def codes(c):
    return c


if __name__ == "__main__":
    cases = list(incidents(sys.argv[1]))
    for fault, c in cases:
        print(f"{fault:12} {c}")
    for render in (codes, sentence):
        hits, total, misses = score(cases, render)
        print(f"\n{render.__name__:9} top-1: {hits}/{total}   misses (truth, got): {misses}")
