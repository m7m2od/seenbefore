# seenbefore

Charts that remember: when a service's metrics move in a strange way, an agent finds the past incident with the
same shape in Meko and says what fixed it. Every fix an engineer confirms makes the next diagnosis faster, on any
service.

Write-up with a replay of 6 recorded incidents: https://m7m2od.github.io/seenbefore/ · Live dashboard (simulated
faults on a small server, running now): http://23.95.192.170:8080/live · Walkthrough video (4:50, design ->
build -> operate): https://m7m2od.github.io/seenbefore/walkthrough.html · 10 slides:
[docs/seenbefore-deck.pdf](docs/seenbefore-deck.pdf)

One real verdict (Run 6 replay, incident 17, logged in `measure.db`):

```
shop-b, incident 17: latency goes up hugely (10x), suddenly, for 10s. errors, cpu, memory, database connection wait stay normal.
Verdict (tier exact, from memory, no model call): Slow database queries
Why: Same shape as incident 2 on shop-a (all 5 metrics match). An engineer confirmed that one as: Slow database queries.
Fix: Find the slow query and add the missing index or roll back the change.
```

shop-b had never seen this fault. shop-a had, and on incident 2 the model got it wrong ("Slow external service");
the engineer corrected it. shop-b then reused that correction. (The engineer in this replay is a script, see
"Limits".)

## Where to find what

| you want | look at |
|---|---|
| the problem and the idea | "The problem", "What it does" |
| design | "How it works", "Architecture", "How Meko is used" |
| build | "What it looks like", "Run it yourself", "Files"; the tests run on every push (Actions tab) |
| deploy | live at http://23.95.192.170:8080/live ; how in "Deploy" |
| operate | "Operations", "What running it on the server changed", "Measured on the server" |
| what Infriqa did and what other tools did | "Built with Infriqa vs other tools" |
| the walkthrough video | https://m7m2od.github.io/seenbefore/walkthrough.html (computer voice, captions on screen) |
| every run, with the guess made before it | `RESULTS.md` |

## The problem

On-call engineers solve the same incident again and again. The fix from last time sits in someone's head or in an
old ticket. And what one service's team learned never reaches the team of the next service, which starts from zero.

## What it does

- Watches the metrics of each service (latency, errors, CPU, memory, database connection wait).
- When they leave their normal range, describes the shape in fixed codes and in one plain sentence.
- Searches Meko once for past confirmed incidents with that shape, plus the runbook.
- Same shape on every metric as a confirmed incident: reuses its cause and fix, no model call.
- Otherwise asks a model (gpt-4.1-mini) to pick a cause from the runbook's closed list.
- Saves a fix as a memory only after a person confirms it; a cause confirmed on 2 services is shared with all.
- Logs every step, Meko call and model call in SQLite, writes each agent's turn to a Meko conversation, and stores
  an audit report per incident.

## What it looks like

![The live dashboard: two services with live charts and a fault button each, health badges, the model budget, counts, and the incident list with cause, how it was found, the engineer's answer, tokens and time.](docs/dashboard.png)

The live dashboard (3 Dec 2026). Click an incident to see why the agent said what it said:

![The Why view of one incident: what happened on the charts, the memories the agent found with their match, what it decided and why, what the engineer said, what was learned, and every Meko call and model call in order.](docs/why.png)

## How it works

```
service -> watcher -> investigator -> engineer -> learner -> Meko
 app.py    (code)     Meko search,     confirms    memory_add, memory_promote,
                      model if needed  the cause   audit report (artifact)
```

- **Watcher** (`agents.py: tick`, plain code): every 5 s it averages the newest 5 s of each service into one row
  and compares it with a normal baseline (the 60 s before the last 20 s). Some metric up on 2 polls in a row ->
  opens an incident and its Meko conversation; a metric going down never opens one. 20 s later `diagnose` turns
  the window into codes (`shape.py: shape_words`), e.g. `p95:up:10x:step:10s err:flat ...`, and a sentence
  (`shape.py: sentence`), because Meko's search reads English. If no metric is up in the newest 10 s by then, the
  change is over: noise, no model call.
- **Investigator** (`agents.py: investigate`): one `context_search`. Each memory hit is scored by
  `shape.py: agreement` (match 1.0 = same shape on all 5 metrics). Three tiers:
  - `exact`: match 1.0, one cause -> reuse it. No model call.
  - `similar`: best match >= 0.8 -> the model compares the 3 closest memories.
  - `new`: nothing close -> the model reads the runbook sections Meko returned.
  The fix shown is always the runbook's or a memory's text, never the model's own words.
- **Engineer**: a person on the dashboard, or the simulated engineer in `chaos.py` / `measure.py`.
- **Learner** (`agents.py: learn`): saves a new memory (or reuses the same one), promotes it to collective memory
  once the cause is confirmed on 2 services, and stores an audit report in Meko.
- **Two logs**: the Meko conversation (one per incident, a turn per agent) and `store.py`'s SQLite `log` table.
- **chaos.py**: traffic plus faults injected on purpose, then the simulated engineer confirms and turns the fault
  off.
- **Dashboard** (`web.py` + `dashboard.html`): charts, incidents, the Why view, the Operations panel.

Most likely to break: the thresholds in `shape.py` ("flat", "step", "ramp") and the watcher's 20 s timing. They are
tuned to these demo services; real metrics are noisier.

## Architecture

![Architecture: two demo services (app.py) send metrics to the watcher; the watcher sends shape codes and a sentence to the investigator; the investigator makes one context_search in Meko (past fixes, collective memory and runbook sections) and calls OpenAI gpt-4.1-mini only for tiers similar and new, at most once per incident; its verdict goes to the engineer (a person on the live page or chaos.py's simulated one); the confirmed cause and fix go to the learner, which calls memory_add, memory_promote and artifact_put in Meko; chaos.py sends traffic and faults to the services; every step goes to the SQLite log (store.py), which web.py and the dashboard read; everything runs on one small VM with systemd units, and only the dashboard port is public.](docs/architecture.svg)

Legend: yellow boxes are our agents (`agents.py`), white boxes are our other code, grey boxes are not ours (Meko,
OpenAI). Arrows carry: metrics (1 row per second) -> shape codes and a sentence -> verdict (cause, fix, reason) ->
confirmed cause and fix -> Meko writes. Every agent step also goes to the SQLite log, which the dashboard reads.
One small VM; only the dashboard port (8080) is public.

## How Meko is used

| Meko feature | Where in the code | Why |
|---|---|---|
| datapack | `meko.py: datapack`, called by `agents.py: setup` | one datapack holds all memory, knowledge, conversations and reports for both services |
| knowledge base | `agents.py: setup` (`knowledgebase_upload_file` of `runbook.md`) | the 8 known causes and fixes; each section has an "On the charts:" line in the words the agent searches with |
| `context_search` | `agents.py: investigate` | one call returns memories, collective memory and runbook sections together |
| `memory_add` | `agents.py: _learn` | only after a person (or the simulated engineer) confirms; the text holds the sentence, cause, fix, service and codes |
| `memory_promote` | `agents.py: _learn` | once a cause is confirmed on 2 services, its memories go to collective memory |
| conversations | `agents.py: trace` (`conversation_create`), `agents.py: turn` (`conversation_add_message`) | one per incident, a turn each for watcher, investigator and learner, with plan and reasoning; Meko attaches the calls made since the last turn, so the conversation is the decision trace |
| artifacts | `agents.py: report` (`artifact_put`); read back by `web.py: report` (`artifact_get`) | one markdown audit report per confirmed incident, built from our log |
| agent ids | `agent_id` on every call in `agents.py` | `investigator:<service>` searches, `learner:<service>` writes, conversation turns use `seenbefore:<service>` and name the agent in their metadata; a memory written by `learner:shop-a` is found by `investigator:shop-b`. The watcher makes no Meko call of its own. |
| `datapack_metrics` | `measure.py: main`, `web.py: memory` | Meko's own token-savings estimate (1000 tokens per item); shown as an estimate, not as real tokens |

## Measured results

**Run 6: the 30-incident replay, model working.** 30 recorded faults (5 fault types x 3, on each of 2 services)
replayed through the real agents by `measure.py`. gpt-4.1-mini, temperature 0. The watcher found 30/30, median 9 s
after the fault started, worst 14 s.

| | with memory | without memory (`MEMORY=0`, runbook only) |
|---|---|---|
| right cause | 28/30 | 26/30 |
| model calls | 17 | 30 |
| tokens (in + out) | 14053 + 2352 | 29563 + 4039 |
| mean per incident | 547 tokens, 1646 ms | 1120 tokens, 2543 ms |
| model cost | $0.0094 | $0.0183 |

Memory saves about half the model calls and tokens. It adds only 2 right answers on this small demo.

| with memory, by group | n | right | from memory, no model call | model calls | mean tokens | mean ms |
|---|---|---|---|---|---|---|
| a. first time a cause is seen | 5 | 4 | 0 | 5 | 1333 | 3224 |
| b. repeat on shop-a | 10 | 9 | 4 | 6 | 492 | 1569 |
| c. first on shop-b, learned on shop-a | 5 | 5 | 3 | 2 | 282 | 1002 |
| d. later repeats on shop-b | 10 | 10 | 6 | 4 | 341 | 1257 |

First time vs repeat: a first-time cause costs one Meko search plus one model call, about 3.2 s and 1333 tokens.
Over the 25 repeats the mean is 1.3 s and 390 tokens; 13 of them needed no model call and took 70-190 ms. Group c
is the cross-service case: shop-b used what shop-a learned.

How it compares, on the same 30 recorded incidents:

| method | right | wrong / unknown | model calls | tokens | dollars |
|---|---|---|---|---|---|
| always guess the most common cause (each of the 5 causes appears 6 times) | 6/30 | 24 / 0 | 0 | 0 | $0 |
| runbook + model, no memory (`MEMORY=0`, Run 6) | 26/30 | 2 / 2 | 30 | 33602 | $0.0183 |
| memory only, model switched off (Run 4, after the fallback fix) | 23/30 | 0 / 7 | 0 | 0 | $0 |
| seenbefore: memory + model (Run 6) | 28/30 | 1 / 1 | 17 | 16405 | $0.0094 |

Meko in that replay, counted (from the log of `measure.db`): 30 `context_search` calls, one per incident; 17
memories written (`memory_add`); 9 `memory_promote` calls to collective memory; 33 conversations (32 incidents + 1
setup) with 90 turns; 30 audit reports stored (`artifact_put`); 1 runbook upload.

**Two faults, one shape.** Every miss in Run 3 was slow_db mixed up with pool_hog. The cause was our simulator: both
faults slept while holding a pool connection, so they were one fault under two names. We fixed the simulator (a
pool hog now takes every connection), not the scorer.

**A shape right after a memory leak.** Incident 13 began while the memory of the leak before it was being freed. So
its shape said "memory goes down a lot" next to "errors go up slowly". The agent answered "unknown" (confidence
0.3) rather than guess. With the model switched off, memory used to guess from matches of 50-67% and was wrong 4
times. Now, below a match of 0.8, it says "unknown": 23 of 30 right, 7 unknown, 0 wrong causes.

**Run 5: live, two services, 25 minutes.** `chaos.py` injected 20 faults (10 per service). Detected 20/20 (median
11 s, worst 15 s), 0 false alarms, 20/20 right, 10 model calls, $0.0056. Answered from memory, no model call: 1 of
the first 6 incidents, 4 of the middle 7, 5 of the last 7. Exact took 137 ms on average, similar 2.7 s, new 2.8 s.
This run was easy: 5 faults with 5 different shapes. 20/20 means "works on these 5 shapes", not more.

**Run 7: the same replay after two fixes found by running on the server.** The watcher now opens only when a
metric is up in the newest 5 s, and tier `new` no longer shows the model weak memory matches (see "Operations").
With memory 30/30 right (17 model calls, $0.0088), without memory 27/30. The watcher found 30/30 (median 9 s, worst
24 s) and the 2 false alarms of Run 6 are gone. Two of the 30 were close calls: one flipped with the prompt, one
only because its incident opened 5 s later. So read 30/30 as "works on these 5 shapes". The tables above and the
write-up page stay on Run 6, whose logs are in the repo.

**What we learned about Meko's search** (runs 1-4c):
- Meko's search reads English, not codes. Codes found the right past incident 1/10 times, sentences 6/10 (Run 1);
  5/15 vs 9/15 with a fifth metric (Run 2). So we store sentences and keep the codes beside them.
- Knowledge must be written in the words the agent searches with. The runbook as first written returned the right
  section for 1 of 5 fault shapes; with one "On the charts:" line per section, 30/30 (Run 4b).
- `limit` does not cap knowledge results: in a mature datapack all 17 collective memories came back every time (Run
  4b).
- Meko's ranking is weak, so we rerank its hits by exact codes: 9/15 -> 10/15, and the right answer was in Meko's
  top 5 every time (15/15, Run 3). We ask for 20 memories and rank them ourselves (Run 4c).

Everything else, including every wrong verdict and why: [RESULTS.md](RESULTS.md).

## Run it yourself

You need: Python 3.12 or newer (standard library only, no pip packages), Meko installed and running on
127.0.0.1:7777 (`meko start`; the token comes from `meko token`), and `OPENAI_API_KEY=...` in `.env`. `meko status`
must say "Context engine ready": without the engine every search fails. `python`
below means Python 3.12 (with uv: `uv run --python 3.12 --no-project python`).

```
# two demo services
DB=shop-a.db PORT=8081 python app.py &
DB=shop-b.db PORT=8082 python app.py &

# agents, fault injector, dashboard: the same OPS_DB and DATAPACK for all three
export OPS_DB=demo.db DATAPACK=seenbefore-demo
python agents.py &
ENGINEER_DELAY=5 python chaos.py &          # a scheduled fault every CHAOS_EVERY s (default 600)
PORT=8000 python web.py &                   # write-up at http://127.0.0.1:8000/, dashboard at /live

# inject one fault now (or click one on the dashboard); wait 30 s for a normal baseline first
curl -X POST -d '{"service":"shop-a","fault":"error_burst"}' http://127.0.0.1:8000/api/fault
```

About a minute later the incident is opened, diagnosed, confirmed by the simulated engineer, and the fault is off.
The first incident's audit report: `http://127.0.0.1:8000/api/report?id=1`. Each new cause costs one model call.

Check the numbers. The recorded runs are in the repo: `shopa.db` and `shopb.db` (the metrics of both shops),
`measure.db` and `measure-nomem.db` (every Meko call, model call and decision of the two replays, Run 6) and
`live.db` (the live run, Run 5). Open them with `sqlite3`, or rebuild the page's numbers from them:

```
python test_shape.py                               # hand-made shapes -> the codes we expect
python test_watcher.py                             # the 30 recorded faults through the real watcher; no Meko, no key
python export.py                                   # measure*.db + shop*.db -> docs/replay.js (the page's numbers)
```

GitHub runs the two tests on every push (`.github/workflows/test.yml`).

Re-run the replay (it replaces `measure.db` and `measure-nomem.db`), or record fresh data first:

```
python measure.py && MEMORY=0 python measure.py    # replays shopa.db and shopb.db through the real agents
DB=shopa.db PORT=8081 python app.py & DB=shopb.db PORT=8082 python app.py &     # only to record again
DB=shopa.db APP=http://127.0.0.1:8081 python load.py 3 & DB=shopb.db APP=http://127.0.0.1:8082 python load.py 3
```

`load.py 3` plays each fault 3 times: 40 s normal, 40 s fault, 40 s recovery, about 32 minutes. To check the replay
without model costs, add `LLM_DAILY_MAX=0`: every model call is refused and the fallback is used. On the Run 6 data
that gives Run 4's numbers: 23/30 right, 13 from memory, 0 wrong causes.

## Operations

The dashboard's Operations panel (the page reads `/api/state` every 2 s; Meko's counts are cached 5 minutes):
- **Health**: each service up or down, Meko up or down, failed model calls, and the heartbeat of the agent loop and
  the fault injector (older than 30 s = stopped). `GET /healthz` returns the same as JSON, with `ok: false` when
  any of them is down. A GitHub Action (`.github/workflows/health.yml`) reads it every 6 hours and fails if it is
  not ok, so a dead demo shows up as a red run and an email.
- **Model budget**: model calls today against `LLM_DAILY_MAX` (500 by default, 300 on the server). Past it, the
  investigator does not call the model: it uses the closest memory if its match is at least 0.8, else says
  "unknown".
- **Cost, latency, Meko**: model tokens and dollars (total and today); typical and slowest-5% time of model and
  Meko calls; Meko's memory counts and its own token estimate.
- **Learning trend**: share right and share answered from memory per 10 confirmed incidents; tokens per incident.

How failures are handled:
- The agent loop never dies: every failure (Meko down, model error, database locked) is logged once as a step with
  `ok=0`, then it tries again in 5 s. The same when it recovers.
- Restart-safe: open and diagnosed incidents come back from SQLite (`agents.py: restore`). Nobody confirms in 10
  minutes -> "unconfirmed", nothing learned. Two confirmations at once: only the first one counts.
- Faults are always switched off: `chaos.py` turns off every fault at start and on stop, and turns a fault off
  after 150 s whatever happens (a timer in memory does it at 160 s if the database fails).
- The dashboard shows old data as old ("Data is old: the dashboard server did not answer"), and seconds with no
  requests as a gap, not as 0.

When something is wrong, look first at the Health badges (or `/healthz`), then at the newest rows with `ok=0` in the
`log` table: they say in plain words what failed.

### What running it on the server changed

Five problems showed up only on the server (3 Dec 2026). Each was found in the logs or the server's own counters,
fixed, and measured again:

| what we saw | how we found it | fix | measured effect |
|---|---|---|---|
| 10 false alarms in the first hour, 5 of them reached the model | `incidents` table, then a replay of that hour's per-second metrics through the watcher: short latency blips on the shared CPU, and latency going *down* after a restart | open only when a metric is up in the newest 5 s; 20 s later, noise if the change is already over | same hour replayed: 22 opens with no fault -> 5, and 13 -> 1 reach the model; all 7 real faults still found. Recorded faults: 30/30 found, 2 false alarms -> 0 (Run 7) |
| an incident where only latency rose was named "Memory leak" | the logged prompt of that incident: it listed two memories with a 67% shape match | tier `new` shows the model the runbook only | replay with memory: 28/30 -> 30/30 right (Run 7) |
| two memory-leak faults at once could pass the 560 MB memory cap, and the kernel would kill Meko | measured memory: 286 MB with no fault, 427 MB at the peak of one | one fault at a time, decided in `chaos.py`; the API answers 429 | 300 pairs of requests sent at the same moment: both accepted 293 times before, 0 times after |
| every dashboard poll read the whole `log` table once per incident | `EXPLAIN QUERY PLAN`: `SCAN log` | an index on `log(conversation)` | `SEARCH log USING INDEX log_conversation` |
| each shop grew from 22 MB to about 90 MB in 2 hours, and the project reached 476 MB of its 480 MB soft limit | memory per unit from the cgroup files, then the open files of one shop: 64 handles on its own database | `app.py: read_metrics` and `web.py: ro` close their SQLite connection themselves. Python 3.12 frees an unclosed one only when its garbage collector runs; the laptop's Python 3.9 frees it at once, so it never showed there | 600 `/metrics` calls on Python 3.12: 74 handles and 188 MB before, 5 handles and 27 MB after. On the server each shop stays at 12 MB with 5 handles (1 hour, sampled every 5 minutes) |

Cost: with memory the 30-incident replay costs $0.0088 (17 model calls); without memory $0.0181 (30 calls).

## Deploy

`deploy/` holds six systemd units, the slice they run in, and `deploy.sh`:
- Units: `seenbefore-shop-a` and `-shop-b` (`app.py` on 127.0.0.1:8081 and :8082), `-agents`, `-chaos` (a fault
  every 900 s, engineer waits 45 s), `-web` (`web.py` on 0.0.0.0:8080 with `PUBLIC=1`: read-only, visitors can
  inject faults but not confirm), and `-meko` (Meko on 127.0.0.1:7777). Only 8080 is public.
- All run as user `seenbefore` in `seenbefore.slice`, with `Restart=always`, `Nice=10`, `NoNewPrivileges`,
  `ProtectSystem=strict` and write access only to `/opt/seenbefore`. `LLM_DAILY_MAX=300`.
- `seenbefore.slice` caps the whole project (memory 560 MB, 70% of one CPU, low CPU weight), because the server
  is shared: whatever a fault does, the server's other services keep their share.
- `deploy.sh` copies the committed code (`git archive HEAD`, not the working tree) to `/opt/seenbefore/app`; data
  stays in `/opt/seenbefore/data`. It copies `.env` (mode 600) and the units, then restarts our units one by one,
  45 s apart. After each restart it checks free memory and load, plus any neighbour services named in
  `deploy/local.env` (not in git), and stops our units if the server looks unwell. Meko is not restarted.
- One-time setup that `deploy.sh` does not do: the user `seenbefore` with home `/opt/seenbefore`, Meko installed
  for that user, and the firewall rule for port 8080.

Measured on the server (3 Dec 2026; 1 CPU, shared with other services):

| what | number | how we know |
|---|---|---|
| CPU, no fault running | about 18% of one CPU for everything (each shop 5.5%, traffic 5.8%, Meko 0.1%) | cgroup `cpu.stat`, 20 s apart |
| memory, no fault running | first hour: 286 MB (Meko 182 MB, each shop about 22 MB). After 7 hours: 364 MB in RAM and 192 MB in swap. Meko's engine process had grown to 364 MB (RAM + swap) and stayed there for the 35 minutes we then watched; all our own processes together use about 85 MB | cgroup `memory.current` and `memory.swap.current`; `VmRSS` + `VmSwap` of the process |
| peak during faults | first hour: 50% CPU, 427 MB. After 7 hours a memory-leak fault peaks at 460 to 480 MB, because Meko had grown: at the soft limit, 80 MB under the cap | same, sampled during 6 injected faults; later every 5 s during 2 memory-leak faults |
| dashboard viewers | 1 or 3 pages polling: the shops' latency does not change (2.3% of seconds above 15 ms, same as with nobody) | a script polling `/api/state` every 2 s from outside, 90 s per case |
| faults found | 7 of 7, 11 to 30 s after the fault started | `chaos` and `incidents` tables |
| model cost | 10 calls, $0.006 | `log` table |
| false alarms in the first hour | 10: 5 closed as noise 20 s later with no model call, 5 reached the model (4 while the services were starting, 1 short latency blip) | `incidents` table |
| live after the watcher fixes, 3.5 hours | 15 faults, 15 found (median 10 s after the request, worst 54 s), 13 named right, 2 wrong (both at 22:00-22:15 UTC, with the project close to its 480 MB soft limit), 1 open with no fault, closed as noise with no model call. 7 model calls, $0.0033 | `chaos`, `incidents` and `log` tables |
| live after the memory fix, 1 hour | 7 faults, 7 found (9 to 26 s after the request), 7 named right, 5 of them from memory. 2 opens with no fault, both closed as noise with no model call. 2 model calls, $0.0009 | same |

## Built with Infriqa vs other tools

With Infriqa (3 Dec 2026):
- **Studio, design from a goal.** We gave the Orchestrator the idea in one line. It drew a generic web app: Chat UI,
  API Gateway, API Service, Database. Too general to build from.
- **Studio, design from this repo.** We linked the repo and asked it to rebuild the architecture. Its draft had 6
  parts: a "Traffic Load Simulator" and 5 "databases". The 5 databases are our recorded test data files. It missed
  the two services, the agents, Meko, the model and the dashboard. We asked it to correct the draft 5 times. Four
  times the answer was a server error (500, 502, "model service unavailable" twice). Once it asked which part to
  remove; we answered, and nothing changed. So the diagram in this README is drawn by hand.
- **Studio, readiness gate.** It gave the repo 70% (4 of 5 checks; the open one is Infriqa's own preview). The gate
  is for Infriqa's managed hosting, which we did not use.
- **AI Hub.** The running app is registered there as an external app with its live URL.
- **AI Operations and AutoRoute.** We looked for our app there. They show nothing for it, because our model calls
  go straight to OpenAI. We tried to create an Infriqa key to send them through Infriqa; the page answered with
  error 500.

With other tools:
- **Code, tests, deploy script, write-up:** Claude Code agents. Every change was run and checked before its commit;
  `RESULTS.md` has each run with the guess made before it.
- **Memory, knowledge, conversations, reports:** Meko.
- **Model:** OpenAI gpt-4.1-mini over plain HTTP, no SDK.
- **Hosting:** one small Linux VM, systemd units, `deploy/deploy.sh`.
- **Operations evidence:** our own Operations panel, `/healthz` and SQLite log; the numbers in "Operations" and
  "Deploy" come from them.
- **Tests on every push:** GitHub Actions. **Write-up page:** GitHub Pages.

![Infriqa Studio's architecture draft from this repo: one "Traffic Load Simulator" component reading from five "Database" nodes named Incidents, Shop A, Shop B, Measurement and Measurement No Memory.](docs/infriqa-draft.jpg)

Infriqa Studio's draft from this repo (3 Dec 2026).

## Limits

- A demo world: two copies of one small service and 5 fault types, injected on purpose.
- The watcher's thresholds are tuned to this demo; real metrics are noisier.
- "Only latency goes up" fits both "Slow database queries" and "Slow external service"; these 5 metrics cannot tell
  them apart until an engineer confirms once (Run 6: runbook alone 3/6 right, with memory 5/6).
- The model's reason text can be loose: two replies called a runbook section a "past incident" (Run 6).
- Meko's local search model (MiniLM) is small, so we rerank its hits by exact codes.
- The engineer in the replay and the live demo is a script that knows the injected fault; the agents never see it.
- One small VM. 30 replayed and 20 live incidents, one run each, no error bars.

## Files

- `app.py`: demo web service with 5 switchable faults; saves 1 metrics row per second (166 lines)
- `load.py`: steady traffic and labeled faults, the answer key (64)
- `shape.py`: metrics window -> codes, sentence, agreement score; no model (77)
- `test_shape.py`: hand-made shapes and the codes we expect (35)
- `test_watcher.py`: the recorded faults through the real watcher, Meko and model stubbed (47)
- `agents.py`: watcher, investigator, learner, audit report (384)
- `meko.py`: smallest Meko client over HTTP; logs every call (65)
- `llm.py`: one model call with a daily budget; logs every call (51)
- `store.py`: the SQLite log: incidents, log, chaos, beat (73)
- `chaos.py`: live demo driver: traffic, faults, simulated engineer, safety limit (169)
- `web.py`: dashboard API and static pages (344)
- `dashboard.html`: the live dashboard and the Why view (499)
- `measure.py`: replays recorded data through the agents (152)
- `eval.py`: runs 1-3: does Meko find the right past incident (97)
- `export.py`: builds `docs/replay.js` from the logged runs (124)
- `runbook.md`: 8 causes with how they look on the charts, symptoms and fix (51)
- `RESULTS.md`: every run, with the guess made before it (367)
- `deploy/`: 6 systemd units (20-23 lines each), `seenbefore.slice` and `deploy.sh` (65)
- `docs/`: the write-up page `index.html` (316), its data `replay.js` (2, built by `export.py`), `architecture.svg`
  (103), three screenshots, the walkthrough video with its page `walkthrough.html`, and the 10 slides `deck.html`
  (298) with their PDF
