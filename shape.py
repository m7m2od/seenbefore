"""Turn a metrics window into fixed words, so the same shape always gives the same text.

Example: p95 latency jumps 3x for 30 s, nothing else moves ->
    "p95:up:3x:step:30s err:flat cpu:flat mem:flat"
Plain code, no LLM: the same numbers always give the same words.
"""
from statistics import median

METRICS = ["p95", "err", "cpu", "mem", "dbwait"]
# A small floor per metric, so 0 -> 0.2 is not an endless jump.
FLOOR = {"p95": 5.0, "err": 0.02, "cpu": 5.0, "mem": 5.0, "dbwait": 5.0}
SIZES = [(10, "10x"), (3, "3x"), (1.5, "1.5x")]
DURATIONS = [(900, "15m+"), (300, "5m"), (60, "1m"), (30, "30s"), (10, "10s"), (0, "<10s")]


def smooth(xs, k=5):
    """Rolling median over k seconds, so one odd second does not count as a shape."""
    return [median(xs[max(0, i - k + 1):i + 1]) for i in range(len(xs))]


def metric_words(name, before, window):
    """Words for one metric. before: normal values; window: values to describe (1 per second)."""
    base, xs, floor = median(before), smooth(window), FLOOR[name]
    dev = [abs(x - base) for x in xs]
    top = max(range(len(xs)), key=dev.__getitem__)          # second of the biggest change
    peak = xs[top]
    ratio = max(peak, base, 0) + floor
    ratio /= min(max(peak, 0), max(base, 0)) + floor
    size = next((word for r, word in SIZES if ratio >= r), None)
    if size is None:
        return f"{name}:flat"
    way = "up" if peak > base else "down"
    big = [i for i, d in enumerate(dev) if d >= dev[top] / 2]  # seconds at half the change or more
    seconds = len(big)
    first = next(i for i, d in enumerate(dev) if d >= dev[top] / 4)
    rise = next(i for i in range(first, len(dev)) if dev[i] >= 0.9 * dev[top]) - first
    speed = "spike" if seconds < 10 else "step" if rise <= 5 else "ramp"
    length = next(word for s, word in DURATIONS if seconds >= s)
    return f"{name}:{way}:{size}:{speed}:{length}"


def shape_words(before, window):
    """before, window: lists of metric rows (dicts). Returns one line of codes."""
    return " ".join(metric_words(m, [r[m] for r in before], [r[m] for r in window]) for m in METRICS)


# Meko's search model reads English, not codes, so we also say the codes in plain words.
NAMES = {"p95": "latency", "err": "errors", "cpu": "cpu", "mem": "memory", "dbwait": "database connection wait"}
SIZE_WORDS = {"1.5x": "a little (1.5x)", "3x": "a lot (3x)", "10x": "hugely (10x)"}
SPEED_WORDS = {"step": "suddenly", "ramp": "slowly", "spike": "in a short spike"}


def sentence(codes):
    """"p95:up:3x:step:30s err:flat ..." -> "latency goes up a lot (3x), suddenly, for 30s. errors stay normal." """
    moved, still = [], []
    for code in codes.split():
        name, *rest = code.split(":")
        if rest == ["flat"]:
            still.append(NAMES[name])
        else:
            way, size, speed, length = rest
            moved.append(f"{NAMES[name]} goes {way} {SIZE_WORDS[size]}, {SPEED_WORDS[speed]}, for {length}.")
    normal = f"{', '.join(still)} stay normal." if still else ""
    return " ".join(moved + [normal]).strip() or "nothing changes."


def agreement(codes_a, codes_b):
    """How alike two code lines are. Per metric: both flat +2; both moved the same way +2,
    +1 if same size, +1 if same speed. Opposite ways or flat vs moved: 0. Length is ignored."""
    score = 0
    for a, b in zip(codes_a.split(), codes_b.split()):
        a, b = a.split(":")[1:], b.split(":")[1:]   # drop the metric name
        if a == ["flat"] and b == ["flat"]:
            score += 2
        elif a != ["flat"] and b != ["flat"] and a[0] == b[0]:
            score += 2 + (a[1] == b[1]) + (a[2] == b[2])
    return score
