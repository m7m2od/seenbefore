"""Our own log in SQLite, so every run can be replayed and checked.

Two tables: `incidents` (one row per incident) and `log` (one row per agent step,
Meko call or model call). The file comes from env OPS_DB (default seenbefore.db).
"""
import json, os, sqlite3, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
  id INTEGER PRIMARY KEY, service TEXT, opened REAL, diagnosed REAL, resolved REAL,
  status TEXT, rows TEXT, codes TEXT, sentence TEXT, conversation TEXT, verdict TEXT,
  cause TEXT, fix TEXT, resolved_by TEXT, correct INTEGER, memory_id TEXT, report TEXT, truth TEXT);
CREATE TABLE IF NOT EXISTS log (
  id INTEGER PRIMARY KEY, ts REAL, conversation TEXT, agent TEXT, kind TEXT, name TEXT,
  ms REAL, ok INTEGER, tokens_in INTEGER, tokens_out INTEGER, cost REAL, input TEXT, output TEXT);
"""
_db = None
clock = time.time      # replay swaps this for the recorded clock


def db():
    """The open database (opened once, WAL so a dashboard can read while we write)."""
    global _db
    if _db is None:
        _db = sqlite3.connect(os.environ.get("OPS_DB", "seenbefore.db"), check_same_thread=False)
        _db.row_factory = sqlite3.Row
        _db.execute("PRAGMA journal_mode=WAL")
        _db.executescript(SCHEMA)
    return _db


def text(x):
    return x if isinstance(x, str) else json.dumps(x)


def log(conversation, agent, kind, name, input="", output="", ms=0, ok=1, tokens_in=0, tokens_out=0, cost=0):
    """Write one log row. kind: step | meko | llm."""
    db().execute("INSERT INTO log (ts, conversation, agent, kind, name, ms, ok, tokens_in, tokens_out, cost, input, output)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (clock(), conversation, agent, kind, name, ms, int(ok), tokens_in, tokens_out, cost,
                  text(input), text(output)))
    db().commit()


def step(conversation, agent, name, output):
    """One agent decision, in plain words."""
    log(conversation, agent, "step", name, output=output)


def get(incident_id):
    return db().execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()


def update(incident_id, **cols):
    sets = ", ".join(f"{k}=?" for k in cols)
    db().execute(f"UPDATE incidents SET {sets} WHERE id=?", [text(v) if isinstance(v, (dict, list)) else v
                                                            for v in cols.values()] + [incident_id])
    db().commit()
