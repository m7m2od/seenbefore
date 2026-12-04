"""Demo web app with faults we can switch on. Saves 1-second metrics to SQLite.

Routes: /home (cheap), /login (uses a small "database" pool), /checkout.
Faults:  POST /fault?name=slow_db&strength=0.3   (strength 0 turns it off)
"""
import http.server, json, mmap, os, random, sqlite3, subprocess, threading, time
from urllib.parse import urlparse, parse_qs

DB = os.environ.get("DB", "metrics.db")
faults = {}                      # name -> strength, e.g. {"slow_db": 0.3}
leak = []                        # memory_leak fault grows this list. mmap blocks, because freed bytearrays
                                 # stay in the process: the next leak would not show on the chart (run 5)
LEAK_MAX = 100e6                 # stop the leak here: a 150 s fault would otherwise take about 1 GB
leaked = 0                       # bytes in `leak`
POOL = 4
pool = threading.Semaphore(POOL) # pretend database connection pool
lock = threading.Lock()
requests_this_second = []        # (latency_ms, status, db_wait_ms)


def handle(route):
    """Do pretend work for one request. Returns (HTTP status, ms spent waiting for a db connection)."""
    if "cpu_hog" in faults:                                   # busy CPU, seconds per request
        t = time.perf_counter()
        while time.perf_counter() - t < faults["cpu_hog"]:
            pass
    global leaked
    if "memory_leak" in faults and leaked < LEAK_MAX:         # bytes kept per request
        size = int(faults["memory_leak"])
        block = mmap.mmap(-1, size)
        block.write(bytes(size))                              # touch the pages so they count as used memory
        leak.append(block)
        leaked += size
    wait = 0.0
    if route == "/login":
        t = time.perf_counter()
        got = pool.acquire(timeout=0.5)
        wait = (time.perf_counter() - t) * 1000
        if not got:
            return 503, wait                                  # no free connection
        try:
            time.sleep(faults.get("slow_db", 0.01))           # query time
        finally:
            pool.release()
    if route == "/checkout" and random.random() < faults.get("error_burst", 0):
        return 500, wait
    return 200, wait


def hog():
    """pool_hog fault: a background job takes every db connection, keeps them `strength` seconds,
    then frees them for half a second. Requests queue for a connection; some give up (503)."""
    while True:
        hold = faults.get("pool_hog")
        if not hold:
            time.sleep(0.2)
            continue
        for _ in range(POOL):
            pool.acquire()
        time.sleep(hold)
        for _ in range(POOL):
            pool.release()
        time.sleep(0.5)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/metrics":
            q = parse_qs(url.query)
            if "since" in q and "until" in q:      # one incident's window, for the dashboard's "why" chart
                return self.reply(200, read_range(float(q["since"][0]), float(q["until"][0])))
            n = int(q.get("n", ["300"])[0])
            return self.reply(200, read_metrics(n))
        if url.path not in ("/home", "/login", "/checkout"):
            return self.reply(404, {"error": "no such route"})
        t = time.perf_counter()
        status, wait = handle(url.path)
        with lock:
            requests_this_second.append(((time.perf_counter() - t) * 1000, status, wait))
        self.reply(status, {"ok": status == 200})

    def do_POST(self):
        global leaked
        url = urlparse(self.path)
        if url.path != "/fault":
            return self.reply(404, {"error": "no such route"})
        q = parse_qs(url.query)
        name, strength = q["name"][0], float(q.get("strength", ["0"])[0])
        if strength > 0:
            faults[name] = strength
        else:
            faults.pop(name, None)
            if name == "memory_leak":
                for block in leak:
                    block.close()                             # gives the memory back to the system
                leak.clear()
                leaked = 0
        self.reply(200, {"faults": faults})

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep the terminal quiet
        pass


def rss_mb():
    """Current memory of this process, in MB (ps works on macOS and Linux)."""
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True)
    return int(out.stdout.strip()) / 1024


def record():
    """Every second: summarize the requests of the last second into one row."""
    db = sqlite3.connect(DB, timeout=30)
    last_cpu = sum(os.times()[:2])
    n = 0
    while True:
        time.sleep(1)
        with lock:
            reqs = requests_this_second[:]
            requests_this_second.clear()
        cpu = sum(os.times()[:2])
        lat = sorted(r[0] for r in reqs)
        p95 = lat[int(len(lat) * 0.95)] if lat else 0.0
        err = sum(r[1] >= 500 for r in reqs) / len(reqs) if reqs else 0.0
        dbwait = max((r[2] for r in reqs), default=0.0)       # worst wait for a db connection
        db.execute("INSERT INTO metrics VALUES (?,?,?,?,?,?,?)",
                   (time.time(), len(reqs), p95, err, (cpu - last_cpu) * 100, rss_mb(), dbwait))
        db.commit()
        last_cpu, n = cpu, n + 1
        if n % 600 == 0:                                      # every 10 minutes: keep only the last 24 h
            db.execute("DELETE FROM metrics WHERE ts < ?", (time.time() - 86400,))
            db.commit()


def read_metrics(n):
    db = sqlite3.connect(DB, timeout=30)
    try:
        # rowid, not ts: rows are saved in time order, and sorting by ts read the whole table on every call
        # (19 ms with 24 h of rows, 0.1 ms this way)
        rows = db.execute("SELECT * FROM metrics ORDER BY rowid DESC LIMIT ?", (n,)).fetchall()
    finally:
        db.close()      # or it stays open until Python's garbage collector runs, with its page cache: +27 MB an hour on the server
    cols = ["ts", "rps", "p95", "err", "cpu", "mem", "dbwait"]
    return [dict(zip(cols, r)) for r in reversed(rows)]


def read_range(since, until):
    """Rows between two times, at most 10 minutes of them. A full scan (no index on ts): about 20 ms, rarely called."""
    until = min(until, since + 600)
    db = sqlite3.connect(DB, timeout=30)
    try:
        rows = db.execute("SELECT * FROM metrics WHERE ts BETWEEN ? AND ? ORDER BY ts", (since, until)).fetchall()
    finally:
        db.close()
    cols = ["ts", "rps", "p95", "err", "cpu", "mem", "dbwait"]
    return [dict(zip(cols, r)) for r in rows]


def init_db():
    db = sqlite3.connect(DB)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS metrics (ts REAL, rps INT, p95 REAL, err REAL, cpu REAL, mem REAL, dbwait REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS incidents (start REAL, end REAL, fault TEXT, strength REAL)")
    db.commit()


if __name__ == "__main__":
    init_db()
    threading.Thread(target=record, daemon=True).start()
    threading.Thread(target=hog, daemon=True).start()
    port = int(os.environ.get("PORT", "8080"))
    print(f"app on :{port}, metrics in {DB}")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
