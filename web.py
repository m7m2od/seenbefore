"""Dashboard: one JSON API over our SQLite log + the live page (dashboard.html) and the write-up (docs/).

  OPS_DB=seenbefore.db PORT=8000 python web.py      -> open http://127.0.0.1:8000

page -> GET /api/state every 2 s -> SQLite (read-only) + each service's /metrics + Meko (cached)
"""
import base64, contextlib, http.server, json, os, socket, sqlite3, threading, time, urllib.request
from urllib.parse import urlparse, parse_qs
import load

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("OPS_DB", "seenbefore.db")
SERVICES = dict(s.split("=", 1) for s in os.environ.get(
    "SERVICES", "shop-a=http://127.0.0.1:8081,shop-b=http://127.0.0.1:8082").split(","))
PUBLIC = os.environ.get("PUBLIC", "0") == "1"
BUDGET = int(os.environ.get("LLM_DAILY_MAX", "500"))
DATAPACK = os.environ.get("DATAPACK", "seenbefore")
MEKO_URL = urlparse(os.environ.get("MEKO_URL", "http://127.0.0.1:7777/mcp"))
lock = threading.Lock()          # one Meko / agents call at a time


class Bad(Exception):
    """A request we refuse: (HTTP status, plain message)."""


def runbook():
    """{cause heading: fix text} from runbook.md."""
    out, cause = {}, None
    for line in open(os.path.join(HERE, "runbook.md")):
        if line.startswith("## "):
            cause = line[3:].strip()
            out[cause] = ""
        elif cause and line.startswith("Fix:"):
            out[cause] = line[4:].strip()
    return out


@contextlib.contextmanager
def ro():
    """A read-only connection, closed at the end of the `with` block (sqlite3's own `with` does not close).
    (mode=ro cannot open a WAL file whose -shm file is missing, so use query_only.)"""
    db = sqlite3.connect(DB)
    try:
        db.execute("PRAGMA query_only=1")
        db.row_factory = sqlite3.Row
        yield db
    finally:
        db.close()


def q(db, sql, *args):
    return [dict(r) for r in db.execute(sql, args)]


def has_table(db, name):
    return bool(q(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", name))


def pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(len(xs) * p))], 1) if xs else None


def meko_up():
    try:
        socket.create_connection((MEKO_URL.hostname, MEKO_URL.port or 80), timeout=0.5).close()
        return True
    except OSError:
        return False


_memory = {"at": 0, "data": None}


def memory():
    """Meko's own counts and token-savings estimate, cached 5 minutes. Never raises."""
    if time.time() - _memory["at"] < 300:
        return _memory["data"]
    try:
        import meko
        with lock:
            dp, conv = datapack_id(), meko.conversation()
            d = meko.call("datapack_describe", datapack_id=dp, conversation_id=conv, agent_id="dashboard")
            m = meko.call("datapack_metrics", datapack_id=dp, conversation_id=conv, agent_id="dashboard")
        keys = ["memory_count", "collective_memory_count", "knowledge_chunk_count", "conversation_count"]
        data = {"ok": True, "datapack": DATAPACK, **{k: d.get(k) for k in keys}, "metrics": m}
    except Exception as e:
        data = {"ok": False, "error": f"Meko did not answer: {e}"[:300]}
    _memory.update(at=time.time(), data=data)
    return data


_dp = {}


def datapack_id():
    import meko
    if DATAPACK not in _dp:
        _dp[DATAPACK] = meko.datapack(DATAPACK)
    return _dp[DATAPACK]


def ops(db):
    """Health, cost and 'is it getting better' numbers, plain SQL over log and incidents.
    Only rows of agents named like 'watcher:shop-a' count; setup and dashboard calls are left out."""
    today = time.time() - time.time() % 86400            # midnight UTC, same as llm.py
    llm = q(db, "SELECT COUNT(*) calls, SUM(ts>=?) calls_today, SUM(ok=0) errors, SUM(tokens_in) tokens_in,"
                " SUM(tokens_out) tokens_out, SUM(cost) cost, SUM(CASE WHEN ts>=? THEN cost END) cost_today"
                " FROM log WHERE kind='llm'", today, today)[0]
    ms = [r["ms"] for r in q(db, "SELECT ms FROM log WHERE kind='llm' AND ok=1")]
    llm.update(p50_ms=pct(ms, .5), p95_ms=pct(ms, .95), budget=BUDGET)
    mk = q(db, "SELECT COUNT(*) calls, SUM(ok=0) errors FROM log WHERE kind='meko' AND agent LIKE '%:%'")[0]
    ms = [r["ms"] for r in q(db, "SELECT ms FROM log WHERE kind='meko' AND agent LIKE '%:%' AND ok=1")]
    mk.update(p50_ms=pct(ms, .5), p95_ms=pct(ms, .95), tools={r["name"]: r["n"] for r in q(
        db, "SELECT name, COUNT(*) n FROM log WHERE kind='meko' AND agent LIKE '%:%' GROUP BY name ORDER BY n DESC")})
    inc = {"total": q(db, "SELECT COUNT(*) n FROM incidents")[0]["n"],
           "status": {r["status"]: r["n"] for r in q(db, "SELECT status, COUNT(*) n FROM incidents GROUP BY status")},
           "tier": {r["t"]: r["n"] for r in q(db, "SELECT json_extract(verdict,'$.tier') t, COUNT(*) n FROM incidents"
                                                  " WHERE verdict IS NOT NULL GROUP BY t")}}
    done = q(db, "SELECT i.id, i.correct, json_extract(i.verdict,'$.tier') tier,"
                 " (SELECT COALESCE(SUM(tokens_in+tokens_out),0) FROM log l WHERE l.conversation=i.conversation"
                 "  AND l.kind='llm') tokens FROM incidents i WHERE i.correct IS NOT NULL ORDER BY i.id")
    inc.update(confirmed=len(done), correct=sum(r["correct"] for r in done))
    trend = []
    for k in range(0, len(done), 10):                     # buckets of 10 confirmed incidents
        b = done[k:k + 10]
        trend.append({"first": b[0]["id"], "last": b[-1]["id"], "n": len(b),
                      "accuracy": sum(r["correct"] for r in b) / len(b),
                      "from_memory": sum(r["tier"] == "exact" for r in b) / len(b),
                      "tokens": sum(r["tokens"] for r in b) / len(b)})
    chaos = None
    if has_table(db, "chaos"):
        chaos = {r["status"]: r["n"] for r in q(db, "SELECT status, COUNT(*) n FROM chaos GROUP BY status")}
    return {"llm": llm, "meko": mk, "incidents": inc, "trend": trend, "memory": memory(), "chaos": chaos,
            "meko_up": meko_up(), **loop_health(db)}


def metrics(url):
    try:
        return json.load(urllib.request.urlopen(url + "/metrics?n=180", timeout=1))
    except Exception:
        return None


def state():
    with ro() as db:
        incidents = q(db, "SELECT id, service, opened, diagnosed, resolved, status, sentence,"
                          " json_extract(verdict,'$.tier') tier, json_extract(verdict,'$.cause') said,"
                          " json_extract(verdict,'$.verdict') verdict, json_extract(verdict,'$.confidence') confidence,"
                          " cause, correct, resolved_by, conversation FROM incidents ORDER BY id DESC LIMIT 50")
        for i in incidents:
            r = q(db, "SELECT COALESCE(SUM(CASE WHEN kind='llm' THEN tokens_in+tokens_out END),0) tokens,"
                      " COALESCE(SUM(CASE WHEN kind IN ('llm','meko') AND agent LIKE 'investigator%' THEN ms END),0) ms"
                      " FROM log WHERE conversation=?", i.pop("conversation"))[0]
            i.update(tokens=r["tokens"], ms=round(r["ms"]))
        services = []
        for name, url in SERVICES.items():
            rows = metrics(url)
            open_ = q(db, "SELECT id, opened FROM incidents WHERE service=? AND status IN ('open','diagnosed')"
                          " ORDER BY id DESC LIMIT 1", name)
            services.append({"name": name, "up": rows is not None, "rows": rows or [],
                             "incident": open_[0]["id"] if open_ else None,
                             "opened": open_[0]["opened"] if open_ else None})
        return {"now": time.time(), "public": PUBLIC, "causes": list(runbook()), "read_only": READ_ONLY if PUBLIC else None, "faults": list(load.FAULTS),
                "services": services, "incidents": incidents, "ops": ops(db)}


def incident(i):
    with ro() as db:
        rows = q(db, "SELECT * FROM incidents WHERE id=?", i)
        if not rows:
            raise Bad(404, "No incident with that id.")
        inc = rows[0]
        for k in ("rows", "verdict"):
            inc[k] = json.loads(inc[k]) if inc[k] else None
        inc["rows"] = full_rows(inc)
        inc["log"] = q(db, "SELECT id, ts, agent, kind, name, ms, ok, tokens_in, tokens_out, cost, input, output"
                           " FROM log WHERE conversation=? ORDER BY ts, id", inc["conversation"])
        return inc


def full_rows(inc):
    """The incident keeps the normal rows before it and the rows after it opened, but not the ~15 s
    between them, where the fault starts. Fill that gap from the service's own metrics (kept 24 h)."""
    r, url = inc["rows"], SERVICES.get(inc["service"])
    if not isinstance(r, dict) or not r.get("baseline") or not r.get("window") or not url:
        return r
    base_end = r["baseline"][-1]["ts"]
    try:
        full = json.load(urllib.request.urlopen(
            f"{url}/metrics?since={r['baseline'][0]['ts']}&until={r['window'][-1]['ts']}", timeout=2))
    except Exception:
        return r                                     # older than 24 h, or the service is down: keep what we have
    if len(full) <= len(r["baseline"]) + len(r["window"]):
        return r
    return {"baseline": [x for x in full if x["ts"] <= base_end], "window": [x for x in full if x["ts"] > base_end]}


def report(i):
    inc = incident(i)
    if not inc["report"]:
        raise Bad(404, "No audit report for this incident yet. It is written when an engineer confirms.")
    # The report lives in the datapack the agents used for this incident; read it from their artifact_put row.
    put = [json.loads(r["input"]).get("datapack_id") for r in inc["log"] if r["name"] == "artifact_put"]
    import meko
    with lock:
        a = meko.call("artifact_get", content_hash=inc["report"], conversation_id=inc["conversation"],
                      datapack_id=put[-1] if put and put[-1] else datapack_id(), agent_id="dashboard")
    return base64.b64decode(a["content_base64"])


READ_ONLY = "This public demo is read-only. A simulated engineer confirms incidents here."


def resolve(body):
    if PUBLIC:
        raise Bad(403, READ_ONLY)
    i, cause, fix = body.get("id"), body.get("cause"), body.get("fix")
    book = runbook()
    if not isinstance(i, int) or cause not in book:
        raise Bad(400, "Send an incident id and one of the runbook causes.")
    if not isinstance(fix, str) or not fix.strip():
        fix = book[cause]                 # no fix typed: use the runbook's
    with ro() as db:
        row = q(db, "SELECT status FROM incidents WHERE id=?", i)
    if not row:
        raise Bad(404, "No incident with that id.")
    if row[0]["status"] != "diagnosed":
        raise Bad(409, f"Incident {i} is {row[0]['status']}; only a diagnosed incident can be confirmed.")
    import agents
    with lock:
        if agents.pack is None:
            agents.setup(DATAPACK)        # find the datapack (the runbook upload is skipped if already there)
        agents.learn(i, cause, fix.strip()[:500], by="human")
    return {"ok": True, "message": f"Saved. Incident {i} confirmed as: {cause}."}


def fault(body):
    svc, name = body.get("service"), body.get("fault")
    if svc not in SERVICES or name not in load.FAULTS:
        raise Bad(400, "Pick a known service and fault.")
    db = sqlite3.connect(DB)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS chaos (id INTEGER PRIMARY KEY, ts REAL, service TEXT, fault TEXT,"
                   " strength REAL, by TEXT, status TEXT, incident INTEGER)")
        db.execute("BEGIN IMMEDIATE")          # check and insert as one step: two requests at once got both 200
        # One fault at a time on the whole server: two memory leaks at once could pass the 560 MB cap (chaos.py).
        busy = db.execute("SELECT service FROM chaos WHERE status IN ('requested','running') ORDER BY id").fetchone()
        if busy:
            raise Bad(429, f"A fault is already running on {busy[0]}. One at a time: try again when it is done.")
        if db.execute("SELECT 1 FROM incidents WHERE service=? AND status IN ('open','diagnosed')", (svc,)).fetchone():
            raise Bad(429, f"{svc} has an open incident. Wait until it is resolved.")
        last = db.execute("SELECT MAX(ts) FROM chaos WHERE service=?", (svc,)).fetchone()[0]
        if last and time.time() - last < 120:
            raise Bad(429, f"{svc} had a fault {int(time.time() - last)} s ago. Try again in {int(120 - time.time() + last)} s.")
        db.execute("INSERT INTO chaos (ts, service, fault, strength, by, status) VALUES (?,?,?,NULL,'visitor','requested')",
                   (time.time(), svc, name))
        db.commit()
    finally:
        db.close()
    return {"ok": True, "message": f"Asked for {name} on {svc}. It starts within a few seconds."}


def loop_health(db):
    """Are the agent and chaos loops alive? Age of each heartbeat in the `beat` table (older than 30 s =
    stopped). Without that table, fall back to the age of the last agent log row."""
    last = q(db, "SELECT MAX(ts) t FROM log WHERE agent LIKE '%:%'")[0]["t"]
    out = {"last_log_age_s": round(time.time() - last, 1) if last else None, "beats": None}
    if has_table(db, "beat"):
        out["beats"] = {r["name"]: {"age_s": round(time.time() - r["ts"], 1), "running": time.time() - r["ts"] <= 30}
                        for r in q(db, "SELECT name, ts FROM beat")}
    return out


def healthz():
    """ok only when Meko, every service and every loop answer. (It used to say ok: true with everything down.)"""
    with ro() as db:
        h = {"meko": meko_up(), "services": {n: metrics(u) is not None for n, u in SERVICES.items()}, **loop_health(db)}
    ok = h["meko"] and all(h["services"].values()) and all(b["running"] for b in (h["beats"] or {}).values())
    return {"ok": ok, **h}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        arg = parse_qs(url.query).get("id", [""])[0]
        self.run(lambda: {
            "/": lambda: page("docs/index.html", "text/html; charset=utf-8"),
            "/live": lambda: page("dashboard.html", "text/html; charset=utf-8"),
            "/replay.js": lambda: page("docs/replay.js", "text/javascript; charset=utf-8"),
            "/architecture.svg": lambda: page("docs/architecture.svg", "image/svg+xml"),
            "/api/state": state, "/healthz": healthz,
            "/api/incident": lambda: incident(num(arg)),
            "/api/report": lambda: ("text/markdown; charset=utf-8", report(num(arg))),
        }.get(url.path, missing)())

    def do_POST(self):
        url = urlparse(self.path)
        def go():
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 <= size <= 10000:
                    raise ValueError
                body = json.loads(self.rfile.read(size) or b"{}")
            except ValueError:
                raise Bad(400, "Send a JSON body.")
            if not isinstance(body, dict):
                raise Bad(400, "Send a JSON object.")
            return {"/api/resolve": resolve, "/api/fault": fault}.get(url.path, lambda b: missing())(body)
        self.run(go)

    def do_PUT(self):
        self.run(not_allowed)
    do_DELETE = do_PATCH = do_PUT

    def run(self, fn):
        try:
            out, status = fn(), 200
        except Bad as e:
            out, status = {"ok": False, "message": e.args[1]}, e.args[0]
        except Exception as e:                 # never crash the server; say what broke
            out, status = {"ok": False, "message": f"Server error: {e}"[:300]}, 500
        if isinstance(out, tuple):
            ctype, data = out
        else:
            ctype, data = "application/json", json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if ctype.startswith("text/markdown"):
            self.send_header("Content-Disposition", 'attachment; filename="incident-report.md"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")      # browsers check for a new page each time; no stale look after a deploy
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def page(name, ctype):
    """One of the fixed static files above. No path from the URL ever reaches open()."""
    return ctype, open(os.path.join(HERE, name), "rb").read()


def num(s):
    if not s.isdigit():
        raise Bad(400, "Add ?id=<incident number>.")
    return int(s)


def not_allowed():
    raise Bad(405, "Use GET or POST.")


def missing():
    raise Bad(404, "No such page.")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"dashboard on http://{host}:{port}, data from {DB}")
    http.server.ThreadingHTTPServer((host, port), Handler).serve_forever()
