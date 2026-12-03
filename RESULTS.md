# Results

## Run 1 (3 Dec 2026): codes vs sentences, Meko memory search, top-1
10 incidents (5 faults x 2, random strength), local Meko 1.20261126.1, MiniLM-L6 embeddings.
Guess before (Claude): codes 6/10, sentences 8/10.

| words sent to Meko | top-1 right |
|---|---|
| codes (`p95:up:10x:step:30s ...`) | 1/10 (chance is ~1/9 per query) |
| plain sentence | 6/10 |

Misses with sentences:
- slow_db <-> pool_hog (3 of 4): their codes are identical. Our 4 metrics can't tell them apart;
  pool_hog was too weak to cause 503s at this traffic level.
- error_burst -> memory_leak (1): "goes up a lot (3x), slowly, for 30s" outweighed the metric name.

Side effect seen: incidents right after memory_leak show "mem:down" (memory freed from the
previous incident lands in the next window).

## Run 2 (3 Dec 2026): same eval, new data, 5th metric dbwait
15 incidents (5 faults x 3, random strength) in metrics2.db. Same eval.py as Run 1.
Guess before (Claude): sentences 10/15.

| words sent to Meko | top-1 right |
|---|---|
| codes | 5/15 |
| plain sentence | 9/15 |

Misses with sentences (truth, got): all 6 are slow_db <-> pool_hog.
(pool_hog, slow_db) x3, (slow_db, pool_hog) x3.
Misses with codes: the same 6, plus (error_burst, memory_leak) x3 and (cpu_hog, slow_db) x2.

What the 15 code lines show:
- dbwait is flat in all 15, even pool_hog. Its raw max is 0.13 ms. Cause: load.py has 4 workers
  that each wait for their reply, and the pool has 4 connections, so nobody ever waits for one.
- So slow_db and pool_hog still give the same codes (`p95:up:10x:step:30s`, rest flat).
- mem:down still shows up right after memory_leak (2 of 3 times: a pool_hog and a slow_db).
- No incident has all codes flat. cpu_hog, error_burst and memory_leak codes look right.

## Run 3 (3 Dec 2026): exact rerank on top of Meko search
Same 15 incidents (metrics2.db). Sentences in Meko; the codes are kept beside each memory.
For each incident: Meko's top 5 other hits, reordered by `agreement(codes)` from shape.py
(ties keep Meko's order).
Guess before (Claude): rerank 13/15.
Codes stored as Meko memory metadata through MCP `memory_add` (the REST memories route drops
metadata). The rerank reads the codes from a local dict, not from Meko.

| | top-1 right |
|---|---|
| Meko alone (sentences) | 9/15 |
| Meko top 5, then rerank | 10/15 |
| right answer was in Meko's top 5 | 15/15 (rerank can't beat this) |
| rerank over all other incidents, no Meko | 10/15 |

Misses after rerank (truth, got): (pool_hog, slow_db) x3, (slow_db, pool_hog) x2.
- The one gain (incident 13, slow_db) is luck: 3 incidents tie at the top score, 2 of them
  pool_hog, and Meko happened to rank the slow_db one first.
- slow_db and pool_hog have the same codes, so `agreement` ties them. No rerank on these codes
  can split them. The fix has to be in the data (dbwait), not in the ranking.
- mem:down after memory_leak hurts: incidents 3 (pool_hog) and 9 (slow_db) both carry it,
  so each one's single best match is the other.
- Top 5 holding the answer 15/15 is not a leak: each fault has 2 others, and the 6
  slow_db/pool_hog incidents fill each other's top 5. Each incident's own memory is dropped by
  id; the memory text is "incident i: <sentence>", with no fault name.

## Run 4 (3 Dec 2026): the agents on recorded data (watcher, memory, learner)
The model could not be called (the OpenAI account had no credits), so this run measures only the watcher, the answers taken straight from memory (tier exact) and the fallback. The tiers `similar` and `new` are NOT measured yet.

Data: shopa.db and shopb.db, 15 labeled faults each (5 faults x 3, random strength), recorded 20:34-20:55.
`measure.py` replays shop-a, then shop-b, through the same `tick`/`investigate`/`learn` code into a fresh
Meko datapack. A simulated engineer confirms each incident at the end of its fault with the answer key.
Re-run (both, about 30 s; costs model calls once there are credits):
```
uv run --python 3.12 --no-project python measure.py && MEMORY=0 uv run --python 3.12 --no-project python measure.py
```
Logs: `measure.db` (memory on), `measure-nomem.db` (memory off).

Guess before (Claude): watcher detects 28/30, 2 false alarms; with memory 26/30 correct, about 8 LLM calls;
without memory 20/30 correct, 30 LLM calls.

**Watcher** (same in both runs)

| | result |
|---|---|
| labeled faults detected | 30/30 |
| delay from fault start to open | median 9 s, worst 14 s |
| alarms with no labeled fault | 2 (see below) |
| noise | 0 |

- The 2 alarms (incidents 16, 32) are real changes, not faults: 42 s after the last fault, load.py stops
  its traffic, rps goes to 0, and p95 reads 0 ("latency goes down a lot"). The watcher does not look at rps.
- Change from the brief: no 60 s cooldown. Faults here are only 40 s apart, so the 60 s baseline
  after an incident always held fault rows, and the cooldown ended 20 s into the next fault. On the first
  4 faults per service that gave a delay of 44-54 s (longer than the fault) and 1 slow_db called noise.
  Now: rows from the last incident and 10 s of recovery are not used; 10 clean seconds are enough for a baseline.
  (A middle version that reused the old baseline gave 2 false alarms: memory stays high after a leak.)

**Thresholds** (match = agreement(j, i) / agreement(j, j), every pair of the 30, codes at diagnosis)

| diagnose after | same-cause pairs (75): =1.0 / >=0.8 / >=0.6 | different-cause pairs (360): =1.0 / >=0.8 / >=0.6 |
|---|---|---|
| 10 s | 20 / 66 / 74 | 0 / 0 / 41 |
| 20 s | 29 / 65 / 74 | 0 / 0 / 43 |
| 30 s | 32 / 65 / 74 | 0 / 0 / 42 |

- DIAGNOSE_AFTER = 20 s: 29 exact pairs vs 32 at 30 s, but at 30 s the window reaches the fault's end.
- SIMILAR = 0.8, not 0.6: no different-cause pair reaches 0.8; 43 reach 0.6. 65 of 75 same-cause pairs reach 0.8.
- No different-cause pair ever has match 1.0, so tier exact cannot pick a wrong cause on this data.

**With memory, by group** (fb = fallback: the model was needed but unavailable; it then takes the best candidate)

| group | n | correct | exact | fallback | model calls ok |
|---|---|---|---|---|---|
| a. first time this cause is seen | 5 | 0 | 0 | 5 | not measured |
| b. repeat on shop-a | 10 | 10 | 4 | 6 | not measured |
| c. first on shop-b, learned on shop-a | 5 | 5 | 3 | 2 | not measured |
| d. later repeats on shop-b | 10 | 10 | 6 | 4 | not measured |
| all | 30 | 25 | 13 | 17 | 0 (17 failed) |
| after the fallback fix (below): b / d | 10 / 10 | 9 / 9 | 4 / 6 | 6 / 4 | |
| after the fallback fix: all | 30 | 23 | 13 | 17 | 0 (17 failed) |

- Tier exact: 13 of 30, right 13/13, no model call, about 60-170 ms (the Meko calls only).
- Fallback: the best candidate was right 12/12 when a memory of the right cause existed; 0/5 when none did (group a).
- After the fallback fix (the fallback uses a memory only if match >= 0.8, else says "unknown"; runbook with
  "On the charts:" lines, see 4b): 23/30. The 5 group-a verdicts are now "unknown" instead of 4 wrong guesses.
  Two right answers became "unknown": 27 (match 0.75) and 13. Wrong causes given: 0. Guessed before: 23/30.
- Surprise in that re-run: for incident 13 Meko's 5 memory hits held no "Bad release" memory at all (best
  match 0.43), while the first run had one at 0.64. Same data, same codes. Memory hits are capped at 5 and
  their order is not stable across runs. Its codes carry `mem:down` left over from the memory leak before it.
- Meko's own estimate after the runbook change: 415800 tokens sent, 6% saved (was 246800 and 43%): more
  runbook sections now match, and Meko counts 1000 tokens per section.
- Memory: 17 memories written, 13 reused (no duplicate written), 9 promote calls (from the first shop-b
  confirmation of each cause on). Meko context_search: 30 calls, median 73 ms, worst 162 ms.
- Without memory (MEMORY=0): 0/30 correct; all 30 needed the model (30 failed calls), so this baseline is
  not measured. Total model cost of both runs: $0.
- Meko `datapack_metrics` (memory run): sent 246800, saved 185200 tokens (43%), 30 searches, 26 knowledge
  items (8 runbook sections + promoted memories). These are Meko's estimates (1000 per chunk), not real tokens.
- Checks: no fault name appears in any Meko or model input (searched the log); no incident had its own memory
  as a candidate.

**Wrong verdicts** (all 5 are the first time a cause is seen, so memory had nothing of that cause):

| incident | truth | codes | got (fallback) |
|---|---|---|---|
| 1 | pool_hog | p95:up:10x:step err:up:3x:ramp dbwait:up:10x:step | unknown (memory empty) |
| 2 | slow_db | p95:up:10x:step, rest flat | Connection pool exhausted (67%) |
| 3 | memory_leak | mem:up:3x:ramp, rest flat | Slow database queries (50%) |
| 4 | cpu_hog | p95:up:1.5x:step cpu:up:3x:ramp | Slow database queries (64%) |
| 5 | error_burst | err:up:10x:step, rest flat | Connection pool exhausted (50%) |

These are the cases the `new` tier (model + runbook) is for. Seen in the logged prompt for incident 2:
Meko's search returned the runbook sections "Traffic surge" and "Memory leak", not "Slow database queries".
The model would still get the 8 cause names in the system prompt, but not the right section's text.

## Run 4b (3 Dec 2026): can Meko find the right runbook section?
Measured by the reviewing agent (not by measure.py): context_search with each incident's shape sentence,
then check if the runbook section of the true cause is among the knowledge hits.

| runbook | right section returned |
|---|---|
| as in run 4, fresh datapack | 1 of 5 fault shapes |
| + one "On the charts:" line per section, fresh datapack | 30/30 (top-1 11/30, top-3 18/30) |
| same, in the mature measure datapack | 22/30 |

Why: Meko's search model matches wording, so knowledge must be written in the words the agent searches
with ("latency goes up", "database connection wait"). Ranking is still weak, so the model gets every
section Meko returns. In the mature datapack Meko also returns all 17 collective memories each time:
`limit` does not cap knowledge results.

### Run 4c (3 Dec 2026): ask Meko for 20 memories instead of 5
Why: in one re-run Meko's 5 memory hits did not hold the right memory for incident 13 (its order
changes a little from run to run). We rerank by codes ourselves, so a longer shortlist costs nothing.
What I expected when I made the change (not written down before the run): 24/30, incident 13 comes back.
Result: 23/30, same as before. Incident 13 is still "unknown": the right memory is found now, but its
match is 0.64 (below 0.8), because its codes carry the leftover "memory goes down" from the leak before it.
So the expectation was wrong: the miss is the shape, not the shortlist. Kept limit=20 (same numbers, stable order).
Checked by re-running `measure.py` (11 s): 30/30 detected, 13 exact (13/13 right), 17 fallbacks, 0 wrong causes.

## Run 6 (3 Dec 2026): the same replay with the model working
Guess before (Claude, written before run 4): with memory 26/30 correct, about 8 LLM calls; without memory
20/30 correct, 30 LLM calls.

Same data and commands as run 4 (`measure.py`, then `MEMORY=0 measure.py`), agents.py as of commit 7067697,
runbook with the "On the charts:" lines. gpt-4.1-mini, temperature 0. All 47 model calls succeeded.
Watcher: 30/30 detected, delay median 9 s, worst 14 s, the same 2 alarms when the load generator stops.

**With memory, by group**

| group | n | correct | exact | similar | new | fallback | model calls | mean tokens | mean ms |
|---|---|---|---|---|---|---|---|---|---|
| a. first time this cause is seen | 5 | 4 | 0 | 0 | 5 | 0 | 5 | 1333 | 3224 |
| b. repeat on shop-a | 10 | 9 | 4 | 5 | 1 | 0 | 6 | 492 | 1569 |
| c. first on shop-b, learned on shop-a | 5 | 5 | 3 | 2 | 0 | 0 | 2 | 282 | 1002 |
| d. later repeats on shop-b | 10 | 10 | 6 | 3 | 1 | 0 | 4 | 341 | 1257 |
| all | 30 | 28 | 13 | 10 | 7 | 0 | 17 | 547 | 1646 |

**Without memory** (MEMORY=0: always the runbook, nothing learned): 26/30 correct, 30 model calls,
mean 1120 tokens and 2543 ms per incident.

| | model calls | tokens in | tokens out | dollars |
|---|---|---|---|---|
| with memory | 17 | 14053 | 2352 | $0.0094 |
| without memory | 30 | 29563 | 4039 | $0.0183 |
| both runs | 47 | 43616 | 6391 | $0.0277 |

- First time a cause is seen: one Meko search plus one model call with the whole runbook, about 3.2 s and 1333 tokens.
- A repeat (25 incidents): 13 answered from memory with no model call in 70-190 ms; the other 12 asked the
  model with the 3 closest memories. Mean 1.3 s and 390 tokens per repeat.
- Memory saves about half the model calls and tokens. It adds only 2 right answers (28 vs 26), but on
  the one shape the runbook cannot settle (below) it was 5/6 right where the runbook alone was 3/6:
  wrong the first time (incident 2), then 5 of 5 after an engineer confirmed that one.
- Meko's estimate (`datapack_metrics`, 1000 tokens per knowledge item, not real tokens): with memory
  426000 sent, 6% saved; without memory 259000 sent, 4% saved.
- Checks: no fault name in any Meko or model input; no incident had its own memory as a candidate;
  in all 47 model verdicts the fix shown is the runbook's or the memory's Fix line, never the model's text.
  28/30 is not from tier exact guessing: no pair of different causes ever has match 1.0 (run 4 table).

**Every wrong verdict**

| run | incident | truth | codes | model said | why |
|---|---|---|---|---|---|
| memory | 2 | slow_db | p95:up:10x:step, rest flat | Slow external service | see 1 |
| memory | 13 | error_burst | err:up:3x:ramp mem:down:3x:step, rest flat | unknown (0.3) | see 2 |
| no memory | 13 | error_burst | same as above | unknown (0.3) | see 2 |
| no memory | 17 | slow_db | p95:up:10x:step, rest flat | Slow external service | see 1 |
| no memory | 22 | slow_db | p95:up:10x:step, rest flat | Slow external service | see 1 |
| no memory | 29 | slow_db | p95:up:3x:step, rest flat | unknown (0.3) | see 1 |

1. "Only latency goes up" fits two runbook sections: "Slow database queries" and "Slow external service".
   Our 5 metrics cannot tell them apart (the slow query does not wait for a pool connection, so dbwait stays
   flat). The model's reason: "without increases in ... database connection wait ... the delay is outside the
   service itself". That is a fair reading of the runbook. The same codes got "Slow database queries" in
   incidents 2, 9 and 14 of the no-memory run, so the answer flips with small prompt changes (service name,
   order of the sections). With memory, once an engineer confirmed incident 2 as a slow query, every later slow_db
   was right (9, 14, 17, 22 by exact match, 29 by similar).
2. Incident 13 starts right after a memory leak. The leak's memory is freed in its window, so the codes say
   "memory goes down a lot" next to "errors go up slowly". No runbook section has memory going down, and
   the past Bad release memories have errors up suddenly. The model said "unknown" rather than guess. That is an
   honest answer to codes that mix two incidents; the fix belongs in the watcher, not the prompt.

Seen in a reply without memory (incidents 17, 22): the reason mentions "past incidents like 'Bad release'",
but no past incidents were in that prompt. The model means the runbook section. The reason text needs care
before people trust it.

## Run 5 (3 Dec 2026): live, two services, 25 minutes, model working
Guess before (Claude): 19/20 detected, 1 false alarm, 17/19 correct, model calls on about a third.

Setup: fresh apps on :8081 and :8082, `chaos.py` (4 traffic workers per service, about 22 requests per second;
a random fault every 75 s +-20% on a quiet service; the simulated engineer confirms 5 s after the verdict with
the answer key, then turns the fault off) and `agents.py`, fresh datapack `seenbefore-live-1796319736`,
OPS_DB `live.db`. 21:42:20 to 22:08:50. gpt-4.1-mini. All 10 model calls succeeded.
(A first live run was stopped after 3 faults because the model came back in the middle of it: its first
call failed, the second worked. It is kept in `live-aborted.db`, not counted.)

| | result |
|---|---|
| faults | 20 (shop-a 10, shop-b 10; every fault came from the schedule) |
| detected | 20/20, delay median 11 s, worst 15 s |
| false alarms (noise or no fault) | 0 |
| verdict right | 20/20, all 20 confirmed by the simulated engineer |
| fault on -> verdict | 29-35 s (detect ~11 s + the 20 s we wait before describing the shape) |
| model calls | 10 (on half the incidents), 8543 tokens in, 1394 out, $0.0056 |

By time order (first, middle, last third of the incidents):

| third | n | exact (memory, no model) | similar (model + 3 memories) | new (model + runbook) |
|---|---|---|---|---|
| 1 | 6 | 1 | 0 | 5 |
| 2 | 7 | 4 | 3 | 0 |
| 3 | 7 | 5 | 2 | 0 |

- Mean time per tier (Meko + model calls of the investigator): exact 137 ms, similar 2.7 s, new 2.8 s.
  Tokens: new about 1300 per incident, similar about 670, exact 0.
- The 5 `new` verdicts are the first time each cause was seen; the model picked the right runbook cause 5/5.
- shop-b learned from shop-a: the first shop-b pool_hog, cpu_hog and slow_db were each `exact` from the
  shop-a memory (no model call). error_burst went the other way (shop-b first, then shop-a by `similar`).
  memory_leak only ever ran on shop-b. Each time a cause was confirmed on the second service, its memories
  were promoted to collective memory: 7 promote calls, for 4 causes.
- The Meko conversations of incidents 5, 12 and 19 each have 3 turns: watcher (no Meko call inside: the
  watcher is plain code, its `conversation_create` comes before the first turn), investigator
  (`context_search`, 108-144 ms) and learner (`memory_add` and/or `memory_promote`).
- Checks: no fault name in any Meko or model input; no incident had its own memory as a candidate.
  Peak memory of a service 128 MB (the leak is now capped at 100 MB); it went back to 20 MB after each leak.

Why better than the guess: live faults run until confirmed, the 5 faults have 5 different shapes on our
5 metrics (slow_db and pool_hog now differ on dbwait), and no shape had leftovers from the fault before
(the leak's memory is now freed, and the schedule waits until the watcher has a clean baseline). So this run
is easy; it does not test the "Slow external service" confusion of run 6. 20/20 means "works on these 5 shapes".

Wrong in this run (found by reading the Meko trace, not by the numbers): incident 5 (pool_hog, tier new) had
the right cause, but the model named a Memory leak memory as "seen before", so the fix shown was the memory
leak's fix. Fixed after the run (commit e503391): a memory counts only if its cause is the verdict's cause.

Changes the live run needed (all in agents.py, app.py, chaos.py; see the commits):
- Start-up false alarm: right after start the baseline held seconds with no traffic (latency 0), so
  normal traffic read as "latency up 3x". Seconds with no requests no longer count as baseline. MIN_BASE stays
  10 s: with this rule there were 0 false alarms in 20 live faults, and a longer minimum only delays detection
  after recovery (seen in a test: 29 s delay when a fault started during the watcher's recovery wait).
- The memory leak used bytearrays; freed memory stayed in the process (116 MB before and after), so the next
  leak would not show. It now uses mmap blocks (116 -> 17.5 MB after freeing) and stops at 100 MB.
- Run 4 numbers are unchanged by these changes (30/30, 23/30, 13 exact, checked with the model unavailable).

## Run 7 (3 Dec 2026): the replay again, after the watcher and tier-new fixes
What changed since Run 6 (only these two touch the replay):
- Watcher (`agents.py: tick`): the newest 5 s, averaged into one row, must have some metric UP against the
  baseline, on 2 polls in a row. Before: any change in the shape of the last 20 s, up or down. And `diagnose`
  calls it noise with no model call when the newest 10 s, averaged, show no metric up (the change is over).
- Tier `new` (`agents.py: investigate`): the prompt holds the runbook sections only. Before, it also listed the
  3 closest memories even when they were weak (under 0.8, e.g. "shape match 67%").

> Guess before the run: watcher finds 30 of 30 again, median delay 9 s, worst 24 s (was 14 s), false alarms 0
> (was 2). With memory 28 or 29 of 30 right (incident 2 may flip to right without the weak match; the weak error
> burst stays "unknown"), 17 model calls give or take 1. Without memory 26 of 30 give or take 1 (same prompt as
> before, so any change is the model's own noise or a shifted diagnosis window).

```
OPS_DB=run7.db python3 measure.py                 # datapack seenbefore-measure-1796325055
MEMORY=0 OPS_DB=run7-nomem.db python3 measure.py  # datapack seenbefore-measure-1796325101
```
Code as of commit f58a981. gpt-4.1-mini, temperature 0. All 47 model calls succeeded.
Both runs: `WATCHER: detected 30/30 labeled faults; delay median 9 s, worst 24 s; false alarms 0; noise 0`.

**With memory, by group** (Run 6 in brackets)

| group | n | correct | exact | similar | new | fallback | model calls | mean tokens | mean ms |
|---|---|---|---|---|---|---|---|---|---|
| a. first time this cause is seen | 5 | 5 (4) | 0 | 0 | 5 | 0 | 5 | 1127 (1333) | 2754 |
| b. repeat on shop-a | 10 | 10 (9) | 4 | 5 | 1 | 0 | 6 | 466 (492) | 1541 |
| c. first on shop-b, learned on shop-a | 5 | 5 | 3 | 2 | 0 | 0 | 2 | 293 (282) | 1018 |
| d. later repeats on shop-b | 10 | 10 | 6 | 3 | 1 | 0 | 4 | 305 (341) | 1077 |
| all | 30 | 30 (28) | 13 | 10 | 7 | 0 | 17 | 494 (547) | 1501 |

**Without memory**: 27/30 correct (Run 6: 26), 30 model calls, mean 1116 tokens and 2254 ms per incident.
By group: a 5/5, b 10/10, c 4/5, d 8/10.

| | model calls | tokens in | tokens out | dollars |
|---|---|---|---|---|
| with memory | 17 (17) | 12451 (14053) | 2359 (2352) | $0.0088 ($0.0094) |
| without memory | 30 (30) | 29566 (29563) | 3916 (4039) | $0.0181 ($0.0183) |

**Verdicts that differ from Run 6** (matched by service + fault + order; the incident ids shift by one after
shop-a because Run 6 had a false alarm there):
- With memory, incident 2 (shop-a slow_db): "Slow external service" -> "Slow database queries", right. Same
  opening time, same codes. The prompt lost only the one 67% match (a pool memory); it is now word for word the
  no-memory prompt, which got this incident right in Run 6 too. So the weak match was what turned it wrong.
- Both runs, incident 13 (shop-a error_burst): "unknown" -> "Bad release", right. The watcher opened 5 s later,
  so the codes changed from `err:up:3x:ramp` to `err:up:3x:spike` (memory still `down:3x`). A different window,
  not the prompt rule: the no-memory run flipped the same way.
- Not a verdict change but a timing one: incident 15 (shop-a memory_leak, a slow ramp) opened 10 s later than in
  Run 6 (24 s after the fault started, the new worst case). Same codes, same verdict (exact).
- Gone: Run 6's 2 false alarms at the end of each replay (latency going down when the load stopped).
- Still wrong without memory: the 3 later shop-b slow_db (two "Slow external service", one "unknown"), the
  same 3 as in Run 6. The runbook alone cannot tell the two slow causes apart (Run 6, note 1).

Watcher replay of the opening rule alone (the real `agents.tick` with Meko and the model stubbed; the recorded
faults are now `test_watcher.py`, the server hour was a scratch script), after the change:
- 30 recorded faults: shop-a 15/15 found, delay median 9 s worst 24 s, shop-b 15/15, median 9 s worst 14 s;
  0 opens with no fault; 0 real faults closed as noise (before: 2 opens with no fault, both reached the model).
- The server's first hour (7 faults, shared CPU, restarts): shop-a 3/3 (delays 7, 10, 29 s), shop-b 4/4
  (9, 10, 11, 27 s); 5 opens with no fault, 4 of them closed as noise by the 20 s look, 1 reached the model
  (before: 22 opens, 13 reached the model). The server's metrics file is not in the repo.

What the guess got right and wrong: the watcher part was right (30/30, 9 s, worst 24 s, 0 false alarms). Model
calls were right (17). With memory was better than guessed: 30/30, not 28-29, because the weak error burst
(incident 13) did not stay "unknown": the later opening gave it a cleaner error code. That is luck of the window,
not proof that mixed shapes are solved. Without memory 27/30 is inside the guess (26 +-1), and for the same reason.
30/30 is on 5 fault shapes in a replay; it does not test anything new beyond Run 6.
