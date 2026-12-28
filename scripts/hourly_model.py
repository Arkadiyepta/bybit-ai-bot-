"""One-hour direction forecast, issued during the PRECEDING hour.

At index i we know candles through i. Candle i+1 is in progress and is
never used. Forecast i+2 from the last 432 already resolved examples.
"""
from math import fsum, tanh

HOUR = 3_600_000
WINDOW = 200
TRAIN = 432
TEST = 336
NAMES = ("balance", "trend", "rsi", "body", "momentum", "volume", "structure")
RIDGE = 72.0
VERSION = "h1-ridge-1"


def sign(n):
    return int(n > 0) - int(n < 0)


def direction(value):
    return "LONG" if value > 0 else "SHORT" if value < 0 else "FLAT"


def ema(prices, n):
    level = fsum(prices[:n]) / n
    for p in prices[n:]:
        level += 2 * (p - level) / (n + 1)
    return level


def rsi(prices):
    changes = [b-a for a, b in zip(prices, prices[1:])]
    gain = sum(max(0, d) for d in changes[:14]) / 14
    loss = sum(max(0, -d) for d in changes[:14]) / 14
    for d in changes[14:]:
        gain = (13*gain + max(0, d)) / 14
        loss = (13*loss + max(0, -d)) / 14
    return 100*gain/(gain+loss) if gain+loss else 50.


def indicators(rows):
    """Match the scanner's EMA/RSI and 16-bar range, on closed H1 bars."""
    px = [r["close"] for r in rows]
    curr = rows[-1]
    fast, slow, strength = ema(px, 20), ema(px, 50), rsi(px)
    tr = [max(r["high"], prev["close"])-min(r["low"], prev["close"])
          for prev, r in zip(rows[-15:-1], rows[-14:])]
    atr = fsum(tr)/14
    if atr <= 0:
        raise ValueError("Flat market feed")
    high = max(r["high"] for r in rows[-17:-1])
    low = min(r["low"] for r in rows[-17:-1])
    c, o = px[-1], curr["open"]
    up, down = curr["high"] > high, curr["low"] < low
    if c > high:
        structure, flag = 1, "breakHigh"
    elif c < low:
        structure, flag = -1, "breakLow"
    elif up and down:
        structure, flag = 0, "both"
    elif up and c < high:
        structure, flag = -1, "sweepHigh"
    elif down and c > low:
        structure, flag = 1, "sweepLow"
    else:
        structure, flag = 0, "range"
    mean_volume = fsum(r["volume"] for r in rows[-25:-1])/24
    if mean_volume <= 0:
        raise ValueError("No previous volume")
    volume = curr["volume"]/mean_volume
    body = tanh((c-o)/atr)
    x = (1., tanh((fast-slow)/atr), tanh((strength-50)/15), body,
         tanh((c-px[-7])/(2*atr)), body*tanh(volume-1), float(structure))
    original = "WAIT"
    if fast > slow and 50 < strength < 70:
        original = "LONG"
    if fast < slow and 30 < strength < 50:
        original = "SHORT"
    detail = dict(close=c, ema20=round(fast, 6), ema50=round(slow, 6),
                  rsi=round(strength, 2), atr=round(atr, 6), relativeVolume=round(volume, 3),
                  change6h=round(c/px[-7]-1, 7), priorHigh=high, priorLow=low, pattern=flag)
    return x, original, detail


def solve(gram, cross):
    """Solve (X'X + lambda I) w = X'y. Positive definite for lambda > 0."""
    d = len(cross)
    a = [row[:] + [y] for row, y in zip(gram, cross)]
    for i in range(d):
        a[i][i] += RIDGE
    for i in range(d):
        p = a[i][i]
        a[i] = [v / p for v in a[i]]
        for j in range(d):
            if i != j:
                k = a[j][i]
                a[j] = [v-k*u for v, u in zip(a[j], a[i])]
    return [row[-1] for row in a]


def forecast(bars, extras=None):
    """Rolling out-of-sample test. No retuning on the scored window."""
    # The first TEST target uses a complete 200-bar input and TRAIN resolved
    # targets. The final live forecast is two indices beyond the last bar.
    needed = WINDOW + TRAIN + TEST + 3
    if len(bars) < needed:
        raise ValueError("Insufficient history")
    bars = bars[-needed:]
    if any(b["time"] - a["time"] != HOUR for a,b in zip(bars,bars[1:])):
        raise ValueError("Non-contiguous hourly data")
    samples = [indicators(bars[i-WINDOW+1:i+1]) for i in range(WINDOW-1, len(bars))]
    outputs = [sign(r["close"] - r["open"]) for r in bars[WINDOW+1:]]
    names = NAMES
    if extras is not None:
        # Keep each historical input aligned with the last observable H1 candle.
        extra_names = tuple(extras[bars[-1]['time']])
        if not extra_names or set(extra_names).intersection(names):
            raise ValueError("Invalid feature names")
        names += extra_names
        for j, (x, old, technical) in enumerate(samples):
            extra = extras[bars[j+WINDOW-1]['time']]
            if tuple(extra) != extra_names or not all(-1 <= v <= 1 for v in extra.values()):
                raise ValueError("Invalid external measurement")
            samples[j] = (x + tuple(extra.values()), old, technical)
    d = len(names)
    gram = [[0.]*d for _ in range(d)]
    cross = [0.]*d

    def observe(j, multiplier):
        x = samples[j][0]
        for k, value in enumerate(x):
            scale = multiplier*value
            cross[k] += scale*outputs[j]
            for m, z in enumerate(x):
                gram[k][m] += scale*z

    start = len(outputs)-TEST
    for j in range(start-1-TRAIN, start-1):
        observe(j, 1)
    test = dict(n=0, correct=0, up=0, down=0, flat=0, previous=0,
                originalN=0, originalHits=0, pairedHits=0,
                start=bars[-TEST]["time"], end=bars[-1]["time"]+HOUR)
    for i in range(start, len(samples)):
        if i > start:
            # At i, label i-2 is now visible. Never include i-1 or i.
            observe(i-2-TRAIN, -1)
            observe(i-2, 1)
        x, old, technical = samples[i]
        weights = solve(gram, cross)
        terms = [v*w for v,w in zip(x,weights)]
        score = fsum(terms)
        # Exact ties use the last visible body direction, then EMA slope.
        pred = 1 if (score or x[3] or x[1] or 1) > 0 else -1
        if i >= len(outputs):
            continue
        y = outputs[i]
        test["n"] += 1
        test["correct"] += int(pred == y)
        test["up" if y > 0 else "down" if y < 0 else "flat"] += 1
        test["previous"] += int(y != 0 and sign(x[3]) == y)
        if old != "WAIT":
            test["originalN"] += 1
            test["originalHits"] += int(old == direction(y))
            test["pairedHits"] += int(pred == y)
    return {"direction": direction(pred), "previousRule": old, "stats": test,
            "features": technical, "score": round(score, 7),
            "contribution": {name:round(v, 7) for name,v in zip(names, terms)},
            "asOf": bars[-1]["time"]+HOUR}
