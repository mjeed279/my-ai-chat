"""Bar loading, validation and seeded synthetic data."""

from __future__ import annotations

import csv
import math
import random
from datetime import datetime, timedelta, time, date

from .models import Bar


class DataError(ValueError):
    pass


def validate(bars: list[Bar]) -> list[Bar]:
    """Reject bars that would make a backtest lie: bad OHLC, non-finite, duplicates, disorder."""
    seen: set = set()
    last: dict[str, datetime] = {}
    for b in bars:
        vals = (b.open, b.high, b.low, b.close)
        if not all(math.isfinite(v) and v > 0 for v in vals):
            raise DataError(f"non-positive or non-finite price at {b.symbol} {b.ts}")
        if b.high < max(b.open, b.close) or b.low > min(b.open, b.close):
            raise DataError(f"OHLC inconsistent at {b.symbol} {b.ts}")
        key = (b.symbol, b.ts)
        if key in seen:
            raise DataError(f"duplicate bar {b.symbol} {b.ts}")
        seen.add(key)
        if b.symbol in last and b.ts < last[b.symbol]:
            raise DataError(f"bars out of order at {b.symbol} {b.ts}")
        last[b.symbol] = b.ts
    return bars


def load_csv(path: str, symbol: str | None = None) -> list[Bar]:
    """CSV with columns timestamp,open,high,low,close[,volume][,symbol].
    Timestamps are ISO 8601, exchange-local (naive or with offset)."""
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            ts = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            if ts.tzinfo is not None:
                raise DataError("convert timestamps to exchange-local time before loading")
            bars.append(Bar(row.get("symbol") or symbol or "X", ts, float(row["open"]),
                            float(row["high"]), float(row["low"]), float(row["close"]),
                            float(row.get("volume") or 0)))
    return validate(bars)


def synthetic(days: int = 20, symbol: str = "SYN", seed: int = 0, start: date = date(2026, 1, 5),
              price: float = 100.0, daily_vol: float = 0.012, drift: float = 0.0) -> list[Bar]:
    """Seeded random-walk minute bars, 09:30-15:59, weekdays only. No exploitable edge."""
    rng = random.Random(seed)
    sigma = daily_vol / math.sqrt(390)
    mu = drift / 390
    bars, d = [], start
    while len(bars) < days * 390:
        if d.weekday() < 5:
            gap = rng.gauss(0, daily_vol / 3)
            price *= math.exp(gap)
            t = datetime.combine(d, time(9, 30))
            for _ in range(390):
                o = price
                path = [o]
                for _ in range(4):
                    path.append(path[-1] * math.exp(rng.gauss(mu / 4, sigma / 2)))
                c = path[-1]
                bars.append(Bar(symbol, t, o, max(path), min(path), c, rng.randint(1000, 5000)))
                price = c
                t += timedelta(minutes=1)
        d += timedelta(days=1)
    return bars
