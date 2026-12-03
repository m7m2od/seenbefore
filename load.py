"""Send steady traffic to the app and play labeled incidents.

Each incident: 40 s normal -> 40 s fault on -> 40 s recovery.
The fault name, strength and time go into the `incidents` table (the answer key).

  python load.py 2      # play every fault 2 times, in random order
"""
import os, random, sqlite3, sys, threading, time, urllib.request

APP = os.environ.get("APP", "http://127.0.0.1:8080")
DB = os.environ.get("DB", "metrics.db")
ROUTES = ["/home", "/login", "/checkout"]
# fault -> (weakest, strongest) strength. Each run picks a random value in between.
FAULTS = {
    "slow_db": (0.1, 0.5),          # seconds per query
    "pool_hog": (0.5, 1.5),         # seconds a connection is held
    "cpu_hog": (0.005, 0.02),       # CPU seconds per request
    "memory_leak": (1e5, 3e5),      # bytes kept per request
    "error_burst": (0.1, 0.4),      # share of /checkout that fails
}
# The answer key: fault -> (runbook cause, fix) that the simulated engineer confirms. Agents never see it.
ANSWERS = {
    "slow_db": ("Slow database queries", "Find the slow query and add the missing index or roll back the change."),
    "pool_hog": ("Connection pool exhausted", "Find the job that holds database connections and release them sooner."),
    "cpu_hog": ("CPU overload", "Profile the service and make the hot code path cheaper."),
    "memory_leak": ("Memory leak", "Restart the service, then put a size limit on what keeps growing."),
    "error_burst": ("Bad release", "Roll back the last release, then fix the checkout bug."),
}


def traffic(rate, app=APP):
    """One worker: about `rate` requests per second to `app`, forever."""
    while True:
        try:
            urllib.request.urlopen(app + random.choice(ROUTES), timeout=5).read()
        except Exception:
            pass                    # 500/503 are expected during faults
        time.sleep(random.expovariate(rate))


def set_fault(name, strength, app=APP):
    req = urllib.request.Request(f"{app}/fault?name={name}&strength={strength}", method="POST")
    urllib.request.urlopen(req, timeout=5).read()


if __name__ == "__main__":
    repeats = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    for _ in range(4):
        threading.Thread(target=traffic, args=(random.uniform(3, 8),), daemon=True).start()
    plan = [f for f in FAULTS for _ in range(repeats)]
    random.shuffle(plan)
    db = sqlite3.connect(DB)
    for i, name in enumerate(plan, 1):
        strength = random.uniform(*FAULTS[name])
        time.sleep(40)
        start = time.time()
        set_fault(name, strength)
        print(f"[{i}/{len(plan)}] {name} strength={strength:.3g}", flush=True)
        time.sleep(40)
        set_fault(name, 0)
        db.execute("INSERT INTO incidents VALUES (?,?,?,?)", (start, time.time(), name, strength))
        db.commit()
    time.sleep(40)
    print("done")
