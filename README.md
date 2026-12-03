# seenbefore

Charts that remember. When a metric chart moves in a strange way, find the past incident
with the same shape, and what fixed it.

## How it works

```
app.py  -> 1 row of metrics per second -> metrics.db
load.py -> traffic + labeled faults (the answer key) -> metrics.db
shape.py: window of rows -> fixed codes   "p95:up:3x:step:30s err:flat ..."
                         -> plain sentence "latency goes up a lot (3x), suddenly, for 30s. ..."
eval.py: sentence -> Meko memory; search with each incident -> is the best other hit the same fault?
agents.py: /metrics -> watcher -> investigator -> verdict -> engineer confirms -> learner -> Meko memory
                                  ^ Meko: memories + runbook.md                          |
                                  +------------------------------------------------------+
```

- `agents.py`: the watcher (plain code) opens an incident when metrics leave normal on 2 polls.
  The investigator searches Meko once. Same shape on every metric as a confirmed past incident ->
  that cause, no model call. Close -> the model compares the 3 closest. Nothing close -> the model
  reads the runbook. Confirmed fixes become memories; a cause confirmed on 2 services is shared.
- `store.py` logs every Meko call, model call and step to SQLite; `measure.py` replays recorded data.
- `chaos.py` (live demo): traffic to every service; fault requests from the `chaos` table (schedule or
  dashboard) -> fault on -> watcher opens an incident -> a clearly labeled simulated engineer confirms
  with the answer key -> fault off. A fault is never on longer than 150 s.
- Restart-safe: an open or diagnosed incident comes back from SQLite; failures are logged and the loop goes on.

- `app.py`: tiny web app (stdlib only). Faults can be switched on: slow_db, pool_hog,
  cpu_hog, memory_leak, error_burst. Each second it saves p95 latency, error share, CPU, memory.
- `load.py`: steady traffic, then for each fault: 40 s normal, 40 s fault, 40 s recovery,
  with a random strength each time. Writes the fault and time into `incidents`.
- `shape.py`: plain code, no LLM. For each metric: direction, size (1.5x, 3x, 10x),
  speed (step, ramp, spike), length. Same numbers always give the same codes.
  Meko's search model reads English, not codes, so `sentence()` turns the codes into words.
- `eval.py`: one number per word style: how often Meko's top hit is the same fault.

Most likely to break: the thresholds in `shape.py` ("flat", "step", "ramp"); real metrics are noisier.

## Run

```
meko start                                  # Meko on 127.0.0.1:7777
python app.py &                             # the app on :8080
python load.py 2                            # every fault twice, ~14 min
python test_shape.py && python eval.py metrics.db

# live: two services, agents, chaos (same OPS_DB and DATAPACK for both loops)
DB=a.db PORT=8081 python app.py & DB=b.db PORT=8082 python app.py &
OPS_DB=live.db DATAPACK=seenbefore-live python chaos.py &    # env CHAOS_EVERY, ENGINEER_DELAY, FAULT_SCALE
OPS_DB=live.db DATAPACK=seenbefore-live python agents.py &
```
