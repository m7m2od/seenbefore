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
