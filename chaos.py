"""Live demo driver: steady traffic, faults now and then, and a simulated engineer who confirms the fix.

  traffic -> every service in SERVICES (4 workers each, like load.py)
  chaos row (requested) -> fault on (running) -> watcher opens incident (linked, truth written)
    -> investigator verdict (diagnosed) -> wait ENGINEER_DELAY -> simulated engineer confirms with the
       answer key (agents.learn) -> fault off (done)

Fault requests come only from the `chaos` table: the dashboard adds rows (by='visitor'), the schedule
here adds one every CHAOS_EVERY seconds (by='schedule'). One fault at a time on the whole server: two memory
leaks at once (one per shop) could pass the slice's 560 MB cap, and the kernel would kill Meko. The simulated
engineer is NOT an agent: it reads the answer key, which no agent may see.

  SERVICES=shop-a=http://127.0.0.1:8081,shop-b=http://127.0.0.1:8082 OPS_DB=live.db python chaos.py
  env: CHAOS_EVERY (600 s), ENGINEER_DELAY (20 s), FAULT_SCALE (1.0, for memory_leak and cpu_hog only),
       TRAFFIC (4 traffic workers per service, at most 4; 1 = about 5 requests per second)
"""
import os, random, signal, sys, threading, time
import agents, load, store

SERVICES = agents.services()
EVERY = float(os.environ.get("CHAOS_EVERY", "600"))
DELAY = float(os.environ.get("ENGINEER_DELAY", "20"))
SCALE = float(os.environ.get("FAULT_SCALE", "1.0"))
TRAFFIC = int(os.environ.get("TRAFFIC", "4"))
QUIET = agents.RECOVER + agents.WINDOW + agents.MIN_BASE + 5   # the watcher is blind this long after an incident
FIND = 60          # no incident this long after the fault started -> missed
MAX_ON = 150       # safety: a fault is never on longer than this, whatever happens
ENGINEER = "simulated engineer"
on = {}            # (service, fault) -> time we turned it on; the safety limit uses this, not SQLite


def say(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


def off(service, fault):
    """Turn one fault off. Returns False if the service did not answer."""
    try:
        load.set_fault(fault, 0, SERVICES[service])
        return True
    except Exception as e:
        say(f"{service}: could not turn {fault} off: {e!r}")
        return False


def all_off():
    for service in SERVICES:
        for fault in load.FAULTS:
            off(service, fault)


def finish(row, status, why):
    if off(row["service"], row["fault"]):       # if the service did not answer, try again next pass
        on.pop((row["service"], row["fault"]), None)
        store.db().execute("UPDATE chaos SET status=? WHERE id=?", (status, row["id"]))
        store.db().commit()
        say(f"{row['service']}: {row['fault']} off ({why}), chaos {row['id']} {status}")


def schedule(now):
    """Add one fault request for a random quiet service: no fault queued or running on ANY service, no open
    incident, and the last incident closed long enough ago that the watcher has a normal baseline again."""
    if store.db().execute("SELECT 1 FROM chaos WHERE status IN ('requested','running')").fetchone():
        return False                            # one fault at a time on the whole server
    busy = {r[0] for r in store.db().execute(
        "SELECT service FROM incidents WHERE status IN ('open','diagnosed') OR resolved > ?", (now - QUIET,))}
    quiet = [s for s in SERVICES if s not in busy]
    if not quiet:
        return False
    store.db().execute("INSERT INTO chaos (ts, service, fault, strength, by, status) VALUES (?,?,NULL,NULL,'schedule','requested')",
                       (now, random.choice(quiet)))
    store.db().commit()
    return True


def start(row, now):
    """Turn a requested fault on. Fault or strength NULL means: pick at random, like load.py."""
    fault = row["fault"] or random.choice(list(load.FAULTS))
    strength = row["strength"] or random.uniform(*load.FAULTS[fault])
    if fault in ("memory_leak", "cpu_hog"):
        strength *= SCALE
    try:
        load.set_fault(fault, strength, SERVICES[row["service"]])
    except Exception as e:
        say(f"{row['service']}: could not turn {fault} on, will try again: {e!r}")
        return
    on[(row["service"], fault)] = now
    # ts becomes the start time, so a restart of chaos.py still knows how long the fault has been on
    store.db().execute("UPDATE chaos SET fault=?, strength=?, status='running', ts=? WHERE id=?",
                       (fault, strength, now, row["id"]))
    store.db().commit()
    say(f"{row['service']}: {fault} on, strength {strength:.3g} (chaos {row['id']}, by {row['by']})")


def follow(row, now):
    """One running fault: link its incident, let the simulated engineer confirm, turn it off."""
    age = now - row["ts"]
    inc = row["incident"] and store.get(row["incident"])
    if not inc:
        found = store.db().execute("SELECT id FROM incidents WHERE service=? AND opened >= ? ORDER BY id LIMIT 1",
                                   (row["service"], row["ts"])).fetchone()
        if found:
            # truth = the answer key. Agents never read this column.
            store.db().execute("UPDATE incidents SET truth=? WHERE id=? AND truth IS NULL", (row["fault"], found[0]))
            store.db().execute("UPDATE chaos SET incident=? WHERE id=?", (found[0], row["id"]))
            store.db().commit()
            inc = store.get(found[0])
            say(f"{row['service']}: incident {inc['id']} opened {inc['opened'] - row['ts']:.0f} s after {row['fault']} "
                f"started, linked to chaos {row['id']}")
    if age > MAX_ON:
        return finish(row, "done" if inc else "missed", f"safety limit: on for {age:.0f} s")
    if not inc:
        if age > FIND:
            finish(row, "missed", f"no incident within {FIND} s")
        return
    if inc["status"] == "diagnosed" and not inc["resolved_by"] and now >= inc["diagnosed"] + DELAY:
        cause, fix = load.ANSWERS[row["fault"]]
        said = agents.learn(inc["id"], cause, fix, by=ENGINEER)
        say(f"{row['service']}: {ENGINEER} confirmed incident {inc['id']} as {cause}: {said}")
        inc = store.get(inc["id"])
    if inc["status"] in ("resolved", "noise", "unconfirmed"):
        finish(row, "done", f"incident {inc['id']} is {inc['status']}"
               + (f" by {inc['resolved_by']}" if inc["status"] == "resolved" else ""))


def main():
    for rate in (5, 3, 6, 8)[:TRAFFIC]:         # all 4: about 20 requests per second per service, like load.py
        for app in SERVICES.values():
            threading.Thread(target=load.traffic, args=(random.uniform(rate - 1, rate + 1), app), daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # so `finally` turns the faults off
    all_off()
    while agents.pack is None:                  # learn() needs the datapack
        try:
            agents.setup()
        except Exception as e:
            say(f"could not set up (Meko or the database), trying again in 5 s: {e!r}")
            time.sleep(5)
    say(f"chaos on {', '.join(SERVICES)}: a fault every {EVERY:.0f} s (+-20%), engineer waits {DELAY:.0f} s, "
        f"fault scale {SCALE}")
    due = time.time() + EVERY * random.uniform(0.8, 1.2)
    try:
        while True:
            now = time.time()
            try:
                if now >= due and schedule(now):
                    due = now + EVERY * random.uniform(0.8, 1.2)
                # One fault at a time: start the oldest request only when nothing runs. The others wait in order.
                if not store.db().execute("SELECT 1 FROM chaos WHERE status='running'").fetchone():
                    row = store.db().execute("SELECT * FROM chaos WHERE status='requested' ORDER BY id").fetchone()
                    if row:
                        start(row, now)
                for row in store.db().execute("SELECT * FROM chaos WHERE status='running' ORDER BY id").fetchall():
                    follow(row, now)
                store.beat("chaos")
            except Exception as e:              # Meko down, database locked, ...: say so and go on
                say(f"chaos pass failed, trying again in 2 s: {e!r}")
                store.db().rollback()           # else a failed write keeps an old snapshot: "locked" forever
            for (service, fault), t in list(on.items()):    # safety, even if the database fails
                if now - t > MAX_ON + 10 and off(service, fault):
                    del on[(service, fault)]
                    say(f"{service}: {fault} off by the safety limit")
            time.sleep(2)
    finally:
        all_off()
        say("stopped; all faults off")


if __name__ == "__main__":
    main()
