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
