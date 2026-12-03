"""Small hand-made shapes with the words we expect. Run: python test_shape.py"""
from shape import metric_words

flat = [100.0] * 30

# Latency jumps from 100 to 400 ms at once, stays 30 s, comes back.
jump = [100.0] * 10 + [400.0] * 30 + [100.0] * 10
assert metric_words("p95", flat, jump) == "p95:up:3x:step:30s", metric_words("p95", flat, jump)

# Memory climbs slowly from 50 to 200 MB over 40 s and stays there.
climb = [50 + 150 * i / 40 for i in range(40)] + [200.0] * 10
got = metric_words("mem", [50.0] * 30, climb)
assert got.startswith("mem:up:3x:ramp"), got

# Errors: 0 -> 30% for 40 s. The floor keeps the ratio finite.
errs = [0.0] * 10 + [0.3] * 40
got = metric_words("err", [0.0] * 30, errs)
assert got == "err:up:10x:step:30s", got

# Small noise is flat.
noise = [100 + (i % 3) * 5 for i in range(50)]
assert metric_words("p95", flat, noise) == "p95:flat"

# One odd second is smoothed away, not a shape.
blip = [100.0] * 20 + [900.0] + [100.0] * 20
assert metric_words("p95", flat, blip) == "p95:flat"

print("all shape tests pass")
