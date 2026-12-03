"""The seenbefore agents. One Meko conversation per incident = its decision trace.

  metrics rows -> tick (watcher, plain code) -> investigate (memory, then LLM if needed) -> verdict
  engineer confirms -> learn (memory, collective memory, audit report)

  python agents.py      # poll every service in env SERVICES every 5 s
"""
import base64, json, os, re, sys, time, urllib.request
from statistics import mean
import llm, meko, store
from shape import METRICS, NAMES, agreement, sentence, shape_words

WINDOW, BASELINE = 20, 60   # the baseline is the 60 s before the last 20 s
DIAGNOSE_AFTER = 20         # seconds after opening before we describe the shape (see RESULTS.md run 4)
LEAD = 5                    # the shape window starts this many seconds before opening
MIN_BASE = 10               # fewest normal seconds we compare against (faults can be only 40 s apart)
RECOVER = 10                # after an incident ends, ignore this many seconds of recovery rows
GIVE_UP = 600               # nobody confirmed in 10 minutes -> unconfirmed, learn nothing
SIMILAR = 0.8               # best match at or above this -> "similar" tier (see RESULTS.md run 4)
MEMORY = os.environ.get("MEMORY", "1") != "0"   # MEMORY=0: ignore memory, learn nothing (baseline run)
RUNBOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runbook.md")
SECTIONS = re.findall(r"^## (.+)\n((?:.+\n?)+)", open(RUNBOOK).read(), re.M)
CAUSES = [name for name, _ in SECTIONS]                          # the closed list of causes
FIXES = {name: (lambda fix: fix[:1].upper() + fix[1:])(re.search(r"^Fix: (.+)$", body, re.M)[1]) for name, body in SECTIONS}

pack = None                 # Meko datapack id, set by setup()
watch = {}                  # service -> {"strikes", "incident", "clean_from"}; rebuilt from SQLite after a restart


def setup(name=None):
    """Find or create the datapack and upload the runbook once. Returns the datapack id."""
    global pack
    pack = meko.datapack(name or os.environ.get("DATAPACK", "seenbefore"))
    up = meko.call("knowledgebase_upload_file", path=RUNBOOK, datapack_id=pack,
                   conversation_id=meko.conversation(), agent_id="seenbefore")
    for _ in range(60):
        if up.get("already_uploaded") or up.get("state") == "completed":
            break
        time.sleep(1)
        up = meko.call("knowledgebase_document_status", document_key=up["document_key"], datapack_id=pack,
                       conversation_id=meko.conversation(), agent_id="seenbefore") | {"document_key": up["document_key"]}
    return pack


def turn(inc, agent, input, output, plan, reasoning):
    """Add one turn to the incident's Meko conversation. Its trace = the Meko calls made since the last turn."""
    meko.call("conversation_add_message", conversation_id=inc["conversation"], datapack_id=pack,
              agent_id=f"seenbefore:{inc['service']}", input=input, output=output, plan=plan,
              reasoning=reasoning, metadata=json.dumps({"agent": agent, "incident": inc["id"]}))


# ---------- watcher ----------

def restore(service):
    """Watcher state from SQLite: the incident still open or diagnosed, and where normal rows start again."""
    live = store.db().execute("SELECT id FROM incidents WHERE service=? AND status IN ('open','diagnosed')"
                              " ORDER BY id DESC", (service,)).fetchone()
    last = store.db().execute("SELECT MAX(resolved) FROM incidents WHERE service=?", (service,)).fetchone()[0]
    return {"strikes": 0, "incident": live and live[0], "clean_from": (last or 0) + RECOVER}


def up(base, rows):
    """Average rows into one row; return its codes that say "up" against the baseline, e.g. ["p95:up:10x:spike:<10s"].
    Mean, not median: errors come in bursts, and a median missed a weak error fault (1 of 30 recorded)."""
    one = {m: mean(r[m] for r in rows) for m in METRICS}
    return [c for c in shape_words(base, [one]).split() if ":up:" in c]


def tick(service, rows, now):
    """One poll of one service. rows: recent metric rows, oldest first, 1 per second. now: the clock."""
    s = watch.get(service) or watch.setdefault(service, restore(service))
    if s["incident"]:
        inc = store.get(s["incident"])
        if not inc["conversation"]:             # Meko was down (or we died) right after the incident opened
            trace(service, inc["id"], "Metrics left their normal range on 2 checks in a row "
                  "(this step is late: Meko or the agents were down when the incident opened).")
            inc = store.get(inc["id"])
        if inc["status"] in ("resolved", "noise", "unconfirmed"):
            s.update(incident=None, strikes=0, clean_from=inc["resolved"] + RECOVER)
        elif now > inc["opened"] + GIVE_UP:
            store.update(inc["id"], status="unconfirmed", resolved=now)
            store.step(inc["conversation"], f"watcher:{service}", "unconfirmed",
                       "Nobody confirmed a cause within 10 minutes. Closed without learning anything.")
            s.update(incident=None, strikes=0, clean_from=now + RECOVER)
        elif inc["status"] == "open" and now >= inc["opened"] + DIAGNOSE_AFTER:
            diagnose(inc, rows, now)
        return
    # Rows of the last incident and its first seconds of recovery do not count as normal.
    # Nor do seconds with no requests: latency 0 there is "no data", not "fast" (start-up false alarm, run 5).
    clean = [r for r in rows if r["ts"] >= s["clean_from"]]
    base = [r for r in clean if now - WINDOW - BASELINE <= r["ts"] < now - WINDOW and r["rps"] > 0]
    win = [r for r in clean if r["ts"] >= now - WINDOW]
    if len(base) < MIN_BASE or len(win) < WINDOW // 2:
        return                                  # not enough clean data yet
    # Only what happens NOW counts, and only a metric going UP. The whole 20 s shape kept a 3-5 s blip (shared CPU)
    # in view for 4 polls, and after a restart latency going DOWN opened incidents: 10 false alarms in the
    # server's first hour. Lower latency, fewer errors, less CPU, memory or waiting is never an incident.
    ups = up(base, win[-5:])                    # the newest 5 s as one row
    s["strikes"] = s["strikes"] + 1 if ups else 0
    if s["strikes"] >= 2:                       # abnormal on 2 polls in a row
        cur = store.db().execute("INSERT INTO incidents (service, opened, status, rows) VALUES (?,?,?,?)",
                                 (service, now, "open", json.dumps({"baseline": base})))
        store.db().commit()
        s["incident"] = cur.lastrowid           # set before calling Meko, so a Meko error cannot open it twice
        trace(service, s["incident"], "Metrics left their normal range on 2 checks in a row: "
              + ", ".join(f"{NAMES[c.split(':')[0]]} is up {c.split(':')[2]}" for c in ups) + ".")


def trace(service, iid, why):
    """Create the incident's Meko conversation (its decision trace) and log why it was opened."""
    conv = meko.call("conversation_create", title=f"{service}: incident {iid}", agent_id=f"seenbefore:{service}",
                     datapack_id=pack, metadata=json.dumps({"incident": iid, "service": service}))["id"]
    store.update(iid, conversation=conv)
    store.step(conv, f"watcher:{service}", "opened", why)


def diagnose(inc, rows, now):
    """Describe the incident's shape against the frozen baseline, then investigate. Noise when every metric is
    flat, or when the change is already over (the newest 10 s, averaged, show no metric up): no model call."""
    base = json.loads(inc["rows"])["baseline"]
    win = [r for r in rows if r["ts"] >= inc["opened"] - LEAD]
    codes = shape_words(base, win)
    text = sentence(codes)
    store.update(inc["id"], rows={"baseline": base, "window": win}, codes=codes, sentence=text)
    agent = f"watcher:{inc['service']}"
    flat = all(c.endswith(":flat") for c in codes.split())
    if flat or not up(base, win[-10:]):
        why = "every metric is back to normal" if flat else "the change lasted a few seconds and is over"
        store.update(inc["id"], status="noise", resolved=now)
        store.step(inc["conversation"], agent, "noise", f"Looked again after 20 s: {why}. Noise.")
        turn(inc, agent, f"{len(win)} s of metrics", "noise",
             ["Compare the window with the normal baseline.", "Check if any metric is still up in the newest 10 s."],
             f"Codes: {codes}. So this was noise: {why}.")
        return
    store.step(inc["conversation"], agent, "shape", text)
    turn(inc, agent, f"{len(win)} s of metrics vs {len(base)} s normal before", text,
         ["Compare the last seconds with the normal baseline.", "Turn the change into fixed codes and plain words."],
         f"Codes: {codes}")
    verdict = investigate(store.get(inc["id"]))
    store.update(inc["id"], status="diagnosed", diagnosed=now, verdict=verdict)


# ---------- investigator ----------

def parse(mid, text, collective):
    """Read a learned memory back from its plain lines."""
    get = lambda prefix: next((l[len(prefix):].strip() for l in text.splitlines() if l.startswith(prefix)), "")
    seen = re.search(r"Seen on (\S+), incident (\d+)", text)
    return {"id": mid, "cause": get("Cause:"), "fix": get("Fix:"), "codes": get("codes:"),
            "service": seen and seen[1], "incident": seen and int(seen[2]), "collective": collective, "text": text}


def candidates(found, codes, inc):
    """Memory hits + collective memory hits, scored by code agreement (1.0 = same shape), best first."""
    out = [parse(m["id"], m["memory"], False) for m in found["memory"]]
    out += [parse(k["metadata_filters"]["memory_id"], k["chunk_text"], True) for k in found["knowledge_base"]
            if k.get("metadata_filters", {}).get("source") == "memory"]
    out = [c for c in out if c["codes"] and (c["service"], c["incident"]) != (inc["service"], inc["id"])]
    out = list({c["id"]: c for c in out}.values())
    for c in out:
        c["match"] = round(agreement(codes, c["codes"]) / agreement(codes, codes), 3)
    return sorted(out, key=lambda c: -c["match"])       # stable: ties keep Meko's order


SYSTEM = f"""You help an on-call engineer of a web shop. A service's metrics just changed shape.
Pick the most likely cause. Use exactly one of these causes, or "unknown":
{chr(10).join('- ' + c for c in CAUSES)}
Reply in JSON with keys: verdict ("seen_before" if a past incident below has the same cause, else "new"),
memory (the id of that past incident, or null), cause, fix, confidence (0 to 1),
reason (2-3 plain sentences a non-engineer can follow; name the past incident and service when you used one)."""


def show(c):
    lines = [l for l in c["text"].splitlines() if not l.startswith("codes:")]
    return f"- id {c['id']} (shape match {c['match']:.0%}):\n  " + "\n  ".join(lines)


def investigate(inc):
    """Find the cause: exact memory match (no LLM), similar memories (LLM), or the runbook (LLM).
    The prompt holds the 3 closest memories in tier `similar` and only the runbook sections in tier `new`."""
    agent, codes = f"investigator:{inc['service']}", inc["codes"]
    found = meko.call("context_search", query=inc["sentence"], conversation_id=inc["conversation"],
                      datapack_id=pack, agent_id=agent, limit=20)["results"]
    cands = candidates(found, codes, inc) if MEMORY else []
    runbook = [k["chunk_text"] for k in found["knowledge_base"]
               if k.get("metadata_filters", {}).get("source") != "memory"]
    best = cands[0] if cands else None
    sure = {c["cause"] for c in cands if c["match"] == 1.0}
    if best and best["match"] == 1.0 and len(sure) == 1:
        tier = "exact"
        n = len(codes.split())
        v = {"verdict": "seen_before", "memory": best["id"], "cause": best["cause"], "fix": best["fix"],
             "confidence": 1.0, "reason": f"Same shape as incident {best['incident']} on {best['service']} "
             f"(all {n} metrics match). An engineer confirmed that one as: {best['cause']}."}
    else:
        tier = "similar" if best and best["match"] >= SIMILAR else "new"
        user = f"Service: {inc['service']}\nWhat changed: {inc['sentence']}\n"
        # Weak matches (under 0.8) stay out of the prompt: in Run 6 they never helped, and on the server the model
        # took the cause of a 67% match (a pure latency incident called "Memory leak ... seen before").
        if tier == "similar":
            user += "\nPast confirmed incidents (closest shape first):\n" + "\n".join(map(show, cands[:3])) + "\n"
        else:
            user += "\nRunbook sections:\n" + "\n\n".join(runbook) + "\n"
        try:
            v = {"verdict": "new", "memory": None, "cause": "unknown", "fix": "", "confidence": 0.0, "reason": ""} \
                | llm.ask(agent, inc["conversation"], SYSTEM, user)
            if v.get("cause") not in CAUSES:
                v["cause"] = "unknown"
            # A past incident counts only if it has the same cause (run 5: the model named a memory-leak memory
            # for a pool verdict, and its fix was shown).
            if v.get("memory") not in [c["id"] for c in cands if c["cause"] == v["cause"]]:
                v["memory"] = None
            v["verdict"] = "seen_before" if v["memory"] else "new"
            # The fix shown is always text an engineer wrote (memory or runbook), never the model's own.
            used = next((c for c in cands if c["id"] == v["memory"]), None)
            v["fix"] = used["fix"] if used else FIXES.get(v["cause"], "")
            # The model sometimes names a memory by its id ("shop-a (d3b0551a)"). Say which incident it is.
            for c in cands:
                v["reason"] = re.sub(r"(?:\b(?:id:?|incident) ?)?" + c["id"][:8] + r"[0-9a-f-]*", f"incident {c['incident']}", str(v["reason"]))
        except Exception:                       # one attempt only; the error itself is in the log
            wanted, tier = tier, "fallback"
            close = best if best and best["match"] >= SIMILAR else None   # never guess from a weak match
            v = {"verdict": "seen_before" if close else "new", "memory": close and close["id"],
                 "cause": close["cause"] if close else "unknown", "fix": close["fix"] if close else "",
                 "confidence": close["match"] if close else 0.0,
                 "reason": f"The model was unavailable, so this is not a checked answer (tier {wanted} needed the model). "
                           + (f"Closest past incident: incident {close['incident']} on {close['service']} "
                              f"({close['match']:.0%} same shape), confirmed as {close['cause']}." if close
                              else "Nothing close enough is in memory, so the cause is unknown.")}
    v["tier"] = tier
    v["candidates"] = [{k: c[k] for k in ("id", "match", "cause", "service", "incident", "collective", "text")}
                       for c in cands[:5]]
    store.step(inc["conversation"], agent, tier, f"{v['cause']}. {v['reason']}")
    turn(inc, agent, inc["sentence"], json.dumps({k: v[k] for k in ("verdict", "cause", "fix", "confidence")}),
         ["Search Meko for past incidents with this shape and the runbook.",
          "Score each past incident by how many metrics have the same shape.",
          {"exact": "Same shape on every metric: reuse that confirmed cause, no model call.",
           "similar": "Close but not the same: ask the model to compare the closest 3.",
           "new": "Nothing close: ask the model to pick a cause from the runbook.",
           "fallback": "The model failed: use the closest past incident."}[tier]],
         v["reason"])
    return v


# ---------- learner ----------

def learn(incident_id, cause, fix, by):
    """An engineer confirmed (or corrected) the cause. Remember the shape, share it, write the report.
    Safe when two processes confirm at once: only the first one to claim the incident does anything."""
    claim = store.db().execute("UPDATE incidents SET resolved_by=? WHERE id=? AND status='diagnosed'"
                               " AND resolved_by IS NULL", (by, incident_id))
    store.db().commit()
    inc = store.get(incident_id)
    if claim.rowcount == 0:
        why = f"Incident {incident_id} is {inc['status']}" + (f", already taken by {inc['resolved_by']}" if inc["resolved_by"]
                                                              else "") + f". Did nothing for {by}."
        store.step(inc["conversation"], f"learner:{inc['service']}", "skipped", why)
        return why
    try:
        return _learn(inc, cause, fix, by)
    except Exception:
        store.update(incident_id, resolved_by=None)     # let someone confirm it again
        raise


def _learn(inc, cause, fix, by):
    incident_id = inc["id"]
    v, svc, conv = json.loads(inc["verdict"]), inc["service"], inc["conversation"]
    agent, now, mid, action = f"learner:{svc}", store.clock(), None, "nothing learned (memory is off)"
    correct = v["cause"] == cause
    if MEMORY:
        same = [c for c in v["candidates"] if c["cause"] == cause and c["match"] == 1.0]
        if same:
            action = f"reused memory {same[0]['id']} (incident {same[0]['incident']} on {same[0]['service']})"
        else:
            text = (f"{inc['sentence']}\nCause: {cause}\nFix: {fix}\n"
                    f"Seen on {svc}, incident {incident_id}. Confirmed by {by}.\ncodes: {inc['codes']}")
            mid = meko.call("memory_add", text=text, conversation_id=conv, datapack_id=pack, agent_id=agent,
                            metadata=json.dumps({"service": svc, "incident": incident_id, "cause": cause}))["results"][0]["id"]
            action = f"saved new memory {mid}"
        services = {r[0] for r in store.db().execute(
            "SELECT service FROM incidents WHERE status='resolved' AND cause=?", (cause,))} | {svc}
        if len(services) >= 2:
            ids = [mid] if mid else []
            ids += [c["id"] for c in v["candidates"] if c["cause"] == cause and not c["collective"]]
            if ids:
                meko.call("memory_promote", memory_ids=ids, conversation_id=conv, datapack_id=pack, agent_id=agent)
                action += f"; promoted {len(ids)} to collective memory (cause seen on {len(services)} services)"
    store.update(incident_id, status="resolved", resolved=now, cause=cause, fix=fix, resolved_by=by,
                 correct=int(correct), memory_id=mid)
    store.step(conv, agent, "learned", f"{by} confirmed: {cause}. The investigator was "
               f"{'right' if correct else 'wrong (it said ' + v['cause'] + ')'}. Then {action}.")
    turn(store.get(incident_id), agent, f"{by} confirmed: {cause}. Fix: {fix}", action,
         ["Check if memory already holds this shape with this cause.", "Save or reuse the memory.",
          "Share it with every service once the cause is confirmed on 2 services."],
         f"The verdict was {'right' if correct else 'wrong'}.")
    store.update(incident_id, report=report(incident_id))
    return action


PLAIN = {"context_search": "searched Meko memory and the runbook", "memory_add": "saved a new memory in Meko",
         "memory_promote": "shared memories with every service (collective memory)",
         "conversation_create": "opened the incident's Meko conversation",
         "conversation_add_message": "wrote a step to the Meko conversation"}


def report(incident_id):
    """Audit report in markdown, from our own log rows. Saved in Meko; returns its content hash."""
    inc = store.get(incident_id)
    v = json.loads(inc["verdict"])
    out = [f"# Incident {incident_id} on {inc['service']}", "",
           f"- What changed: {inc['sentence']}", f"- Verdict ({v['tier']}): {v['cause']}. {v['reason']}",
           f"- Confirmed by {inc['resolved_by']}: {inc['cause']} ({'verdict right' if inc['correct'] else 'verdict wrong'})",
           f"- Fix: {inc['fix']}", "", "| time | agent | what happened |", "|---|---|---|"]
    for r in store.db().execute("SELECT * FROM log WHERE conversation=? ORDER BY id", (inc["conversation"],)):
        if r["kind"] == "step":
            what = r["output"]
        elif r["kind"] == "llm":
            what = f"asked {r['name']} ({r['tokens_in']} tokens in, {r['tokens_out']} out, {r['ms']:.0f} ms)" \
                   if r["ok"] else f"asked {r['name']}, but the call failed"
        else:
            what = f"{PLAIN.get(r['name'], r['name'])} ({r['ms']:.0f} ms{'' if r['ok'] else ', failed'})"
        out.append(f"| {time.strftime('%H:%M:%S', time.localtime(r['ts']))} | {r['agent']} | {what} |")
    text = "\n".join(out) + "\n"
    return meko.call("artifact_put", filename=f"incident-{incident_id}.md", content_type="text/markdown",
                     content_base64=base64.b64encode(text.encode()).decode(), conversation_id=inc["conversation"],
                     datapack_id=pack, agent_id=f"learner:{inc['service']}")["content_hash"]


def services():
    return dict(s.split("=", 1) for s in os.environ.get(
        "SERVICES", "shop-a=http://127.0.0.1:8081,shop-b=http://127.0.0.1:8082").split(","))


def problem(trouble, agent, what):
    """Log a failure once (one step row, ok=0) and again when it changes or ends. Never raises."""
    try:
        store.db().rollback()                   # else a failed write keeps an old snapshot: "locked" forever
    except Exception:
        pass
    if trouble.get(agent) == what:
        return
    trouble[agent] = what
    try:
        store.log(None, agent, "step", "error" if what else "recovered", output=what or "Working again.", ok=not what)
    except Exception as e:
        print("could not log:", repr(e), file=sys.stderr, flush=True)
    print(time.strftime("%H:%M:%S"), agent, what or "working again", file=sys.stderr, flush=True)


def main():
    """Poll every service every 5 s. Engineers confirm through learn() (the dashboard or chaos.py).
    Nothing here may stop the loop: every failure is logged in plain words and we try again in 5 s."""
    trouble = {}
    while pack is None:
        try:
            setup()
            problem(trouble, "seenbefore", None)
        except Exception as e:
            problem(trouble, "seenbefore", f"Could not set up (Meko or the database), trying again in 5 s: {e!r}"[:500])
            time.sleep(5)
    print(f"watching {', '.join(services())} into datapack {pack}", flush=True)
    while True:
        for name, url in services().items():
            try:
                rows = json.load(urllib.request.urlopen(f"{url}/metrics?n=120", timeout=5))
            except Exception as e:
                problem(trouble, f"watcher:{name}", f"Could not read the metrics of {name}: {e!r}"[:500])
                continue
            try:
                tick(name, rows, time.time())
                problem(trouble, f"watcher:{name}", None)
            except Exception as e:              # Meko down, model error, database locked, a bad row ...
                problem(trouble, f"watcher:{name}", f"Watching {name} failed, trying again in 5 s: {e!r}"[:500])
        try:
            store.beat("agents")
            problem(trouble, "seenbefore", None)
        except Exception as e:
            problem(trouble, "seenbefore", f"Could not write the heartbeat: {e!r}"[:500])
        time.sleep(5)


if __name__ == "__main__":
    main()
