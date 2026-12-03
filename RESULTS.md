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

Same data and commands as run 4 (`measure.py`, then `MEMORY=0 measure.py`), agents.py as of commit 812e34e,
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
