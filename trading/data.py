"""Bar loading, validation, completeness and seeded synthetic data.

A file written by ``trading.fetch`` has a record next to it (``<file>.meta.json``: feed, period,
adjustment, gaps, SHA-256). ``load_csv`` refuses the file when it is no longer the one recorded.
Yearly parts joined into one file (``data/<year>/QQQ.csv`` -> ``data/cache/QQQ.csv``) are recognised:
the joined file must be exactly those recorded parts. Any other file without a record was made by
hand. It can be read, but ``provenance``, which every study writes into its result, says so, and
``doubts`` keeps a result that rests on it, or on a file with missing sessions, from being positive.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
from datetime import datetime, timedelta, time, date

from .hours import close_time
from .models import UNKNOWN, Bar, bad_bar

CALENDAR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prereg", "nyse-2016-2026.json")


class DataError(ValueError):
    pass


def validate(bars: list[Bar]) -> list[Bar]:
    """Reject bars that would make a backtest lie: bad OHLC, non-finite, a negative or infinite
    volume, duplicates, disorder. A volume nobody reported is NaN and passes: it is known to be unknown."""
    seen: set = set()
    last: dict[str, datetime] = {}
    for b in bars:
        why = bad_bar(b)
        if why:
            raise DataError(f"{why} at {b.symbol} {b.ts}")
        key = (b.symbol, b.ts)
        if key in seen:
            raise DataError(f"duplicate bar {b.symbol} {b.ts}")
        seen.add(key)
        if b.symbol in last and b.ts < last[b.symbol]:
            raise DataError(f"bars out of order at {b.symbol} {b.ts}")
        last[b.symbol] = b.ts
    return bars


def _nyse(year: int) -> set[date]:
    """The full-day holidays of a year by the exchange's rules (Juneteenth since 2022)."""
    def nth(month, weekday, n):                         # n-th weekday of the month; -1 = the last
        first = date(year, month, 1)
        d = first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1 if n > 0 else 3))
        return d + timedelta(days=7) if n < 0 and (d + timedelta(days=7)).month == month else d

    a, b, c = year % 19, year // 100, year % 100        # Gregorian Easter; Good Friday is two days before
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    easter = date(year, (h + k - 7 * m + 114) // 31, (h + k - 7 * m + 114) % 31 + 1)
    out = {nth(1, 0, 3), nth(2, 0, 3), easter - timedelta(days=2), nth(5, 0, -1), nth(9, 0, 1), nth(11, 3, 4)}
    for mo, dy in ((1, 1), (6, 19), (7, 4), (12, 25)):
        d = date(year, mo, dy)
        if d.weekday() == 5 and mo == 1 or mo == 6 and year < 2022:
            continue                                    # a Saturday New Year is not moved to the old year
        out.add(d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d)
    return out


def trading_days(start: date, end: date) -> list[date]:
    """NYSE sessions from start to end: the exchange's calendar for 2016-2026, its rules outside
    (a day of mourning declared later is not known here and shows as a missing session)."""
    with open(CALENDAR, encoding="utf-8") as f:
        off = {date.fromisoformat(d) for d in json.load(f)["holidays"]}
    known = {d.year for d in off}
    for y in range(start.year, end.year + 1):
        if y not in known:
            off |= _nyse(y)
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [d for d in days if d.weekday() < 5 and d not in off]


def gaps(bars: list[Bar], start: date, end: date, share: float = 0.9) -> dict:
    """What one symbol's bars lack against the calendar. ``missing``: sessions without a bar;
    ``short``: sessions that start more than 5 minutes late or hold under ``share`` of the minutes."""
    by: dict[date, list[time]] = {}
    for b in bars:
        if time(9, 30) <= b.ts.time() < close_time(b.ts.date()):
            by.setdefault(b.ts.date(), []).append(b.ts.time())
    days = trading_days(start, end)
    size = {d: 390 if close_time(d) == time(16) else 210 for d in days}
    seen = [d for d in days if d in by]
    return {"sessions": len(days), "missing": [str(d) for d in days if d not in by],
            "short": {str(d): f"{len(by[d])} of {size[d]} minutes from {min(by[d]):%H:%M}" for d in seen
                      if len(by[d]) < share * size[d] or min(by[d]) > time(9, 35)},
            "missing_minutes": sum(size[d] - len(by[d]) for d in seen), "unknown_volume": sum(math.isnan(b.volume) for b in bars),
            "unexpected": sorted(str(d) for d in set(by) - set(days) if start <= d <= end)}


def record(path: str) -> dict | None:
    """What ``trading.fetch`` wrote down about this file, or None."""
    try:
        with open(path + ".meta.json", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def fingerprint(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def known_file(path: str) -> None:
    """Refuse a CSV that changed since its record was written. One without a record is accepted."""
    known = record(path)
    if known and known.get("sha256") != fingerprint(path):
        raise DataError(f"{path} is not the file its record describes: fetch it again")


def _stamps(path: str) -> list[str]:
    with open(path, newline="", encoding="utf-8") as f:
        return [r["timestamp"] for r in csv.DictReader(f)]


def _parts(path: str) -> list[dict] | None:
    """The records of the yearly files that ``path`` is made of, or None. ``<root>/cache/X.csv`` is made of
    ``<root>/<year>/X.csv`` when it holds their rows, in order, and nothing else."""
    root, name = os.path.dirname(os.path.dirname(os.path.abspath(path))), os.path.basename(path)
    years = sorted(y for y in (os.listdir(root) if os.path.isdir(root) else ()) if len(y) == 4 and y.isdigit() and os.path.exists(os.path.join(root, y, name)))
    files = [os.path.join(root, y, name) for y in years]
    known = [record(p) for p in files]
    if not files or not all(known) or any(k["sha256"] != fingerprint(p) for k, p in zip(known, files)):
        return None
    rows: list[str] = []
    for p in files:
        with open(p, encoding="utf-8") as f:
            rows += f.read().splitlines()[bool(rows):]
    with open(path, encoding="utf-8") as f:
        return known if f.read().splitlines() == rows and len({(k["feed"], k["symbol"], k["adjustment"]) for k in known}) == 1 else None


def provenance(path: str) -> dict:
    """Where a data file comes from and what it lacks, for the result that was made with it."""
    known_file(path)
    known = record(path)
    parts = [known] if known else _parts(path) or []
    stamps = _stamps(path)
    if not stamps:
        raise DataError(f"no bars in {path}")
    bars = [Bar("X", datetime.fromisoformat(t[:19]), 1, 1, 1, 1) for t in stamps]
    first, last = bars[0].ts.date(), bars[-1].ts.date()
    if parts and "start" in parts[0]:                # what was asked for, so that a session lost at either end shows too
        first = min(first, date.fromisoformat(parts[0]["start"]))
        last = max(last, min(date.fromisoformat(parts[-1]["end"]), date.fromisoformat(parts[-1]["fetched_at"][:10]) - timedelta(days=1)))
    g, src = gaps(bars, first, last), parts[0] if parts else {}
    return {"file": os.path.basename(path), "origin": "fetched" if known else "joined" if parts else "made by hand", "feed": src.get("feed"), "adjustment": src.get("adjustment"), "sha256": fingerprint(path),
            "from": str(bars[0].ts.date()), "to": str(bars[-1].ts.date()), "sessions": g["sessions"], "missing": g["missing"],
            "known_gaps": sorted({d for k in parts for d in k.get("known_gaps", ())}),
            "short_sessions": len(g["short"]), "missing_minutes": g["missing_minutes"]}


MAX_LOST = 0.01           # of the sessions; more than that and what is missing may be the story


def doubts(*files: dict) -> list[str]:
    """Why a result made with these files (``provenance``) may not be called positive."""
    out = []
    for p in files:
        if p["origin"] == "made by hand":
            out.append(f"{p['file']}: no record of its origin")
        if len(p["missing"]) > MAX_LOST * p["sessions"]:
            out.append(f"{p['file']}: {len(p['missing'])} of {p['sessions']} sessions missing")
    return out


def separate(train, test, sessions, embargo: int = 1) -> None:
    """Raises unless ``embargo`` whole sessions of ``sessions`` lie between the last day a model or a choice
    learned from and the first day it is judged on. Every outcome ends in its own session (the engine
    and ``ml.fills`` see to that), so with one session between them no training outcome touches the test.
    Every walk-forward calls this on every fold; a test finds one that does not."""
    a, b = max(train, default=None), min(test, default=None)
    if a is None or b is None:
        return
    between = sum(a < d < b for d in set(sessions))
    if not a < b or between < embargo:
        raise DataError(f"training to {a} and test from {b}: {between} sessions between them, {embargo} needed")


def load_csv(path: str, symbol: str | None = None) -> list[Bar]:
    """CSV with columns timestamp,open,high,low,close[,volume][,symbol].
    Timestamps are ISO 8601, exchange-local (naive or with offset)."""
    known_file(path)
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            ts = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            if ts.tzinfo is not None:
                raise DataError("convert timestamps to exchange-local time before loading")
            bars.append(Bar(row.get("symbol") or symbol or "X", ts, float(row["open"]),
                            float(row["high"]), float(row["low"]), float(row["close"]),
                            float(row["volume"]) if row.get("volume") else UNKNOWN))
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
