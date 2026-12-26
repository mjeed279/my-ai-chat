"""How many sessions could the replay of the bot's decisions (``decisions.py``) judge at all, on IEX's own history?

    python -m trading.coverage --out iex-coverage.json

The replay refuses a check when a bar that it is measured from is missing, was dropped by the bot's filter, or may have been
judged otherwise by it because of a missing minute. Each of those rules costs days. This counts them, before any is used.
Read only, no order, no signal, price or return in the result: counts alone. It says nothing about a strategy, so it is no trial.

- The sample is fixed here, before the run: every session of ``FIRST`` to ``LAST``, none left out. It ends before the
  period that registered studies judge (2024 onwards); IEX's free history begins on 2020-07-27.
- Every session is asked as ``session.replayed`` does it: a fresh filter and strategy, on the bars from 35 days before to its close.
- The judge is ``decisions.differences`` itself, asked about three made-up bots: one flat all day, one long and one short
  from the first minute. Only whether every check was replayed is read. A real day lies between: it holds for a part of the day.
- ``own``: the same question about the session's own open and bells alone, without what the warm-up needs. The distance to
  ``flat`` is what the 14 sessions before cost.
- Each needed minute (open, bell of a check, close) of each session is one of: ok; missing in the source; dropped by the
  filter whatever the missing minutes were (with its reason); undetermined, there but perhaps judged otherwise.
- A month that could not be read completely is ``unread``: its sessions, and those whose warm-up reaches into it, are counted
  apart and never as minutes without a trade.
- For a needed minute without a bar IEX's trades of exactly that minute are asked for. An empty, complete answer shows that
  the feed's history has no trade there today. It does not show what the bot received, nor that nothing traded elsewhere.

This measures the history as it is read again now, not what the bot saw live.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time as clock
import urllib.error
import urllib.parse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, time, timedelta, timezone

from . import decisions
from .alpaca_data import NY, _get, next_token
from .atomic import write_json
from .data import trading_days
from .guard import LiveTradingBlocked
from .hours import EARLY, close_time
from .live_guard import BarFilter
from .paper import live_bars
from .strategies.noise import NoiseBoundaryMomentum

SYMBOL, FIRST, LAST, WARMUP = "QQQ", date(2020, 9, 1), date(2023, 12, 29), 35
TRADES_URL = "https://data.alpaca.markets/v2/stocks/trades"
ASK_AT_MOST = 1500                    # minutes asked for their trades, the oldest first; the rest is counted as not asked
CODE = ("decisions.py", "live_guard.py", "strategies/noise.py", "hours.py", "data.py", "coverage.py")
BOTS = ("flat", "long", "short")
MINUTE = timedelta(minutes=1)


def at(d: date, minutes: int) -> datetime:
    return datetime.combine(d, time(9, 30)) + timedelta(minutes=minutes)


def needed(d: date) -> dict[datetime, str]:
    """{minute: open, bell or close} that the replay of ``d`` or of a later session is measured from."""
    end = datetime.combine(d, close_time(d))
    bells = {at(d, decisions.EVERY * k - 1): "bell" for k in decisions.expected(at(d, 0), end)}
    return {at(d, 0): "open", **bells, end - MINUTE: "close"}


def story(bot: str, d: date) -> list[dict]:
    """The log of a made-up bot that held from the first minute to the close, or never."""
    if bot == "flat":
        return []
    order = f"x-e-{at(d, -1):%Y%m%d%H%M}{'L' if bot == 'long' else 'S'}"
    return [{"kind": "entry", "order": order}, {"kind": "exposure", "start": at(d, 0).isoformat(), "end": datetime.combine(d, close_time(d)).isoformat()}]


def session(d: date, bars: list) -> dict:
    """What the replay could say about ``d``. ``bars``: from ``WARMUP`` days before to its close."""
    want, there, flt = needed(d), {b.ts for b in bars}, BarFilter()
    _, sure, came = decisions.certain(bars, flt)
    why = {}
    for t, reason in flt.dropped:
        why.setdefault(t, reason)
    minutes = [[what, "ok" if t in sure else "missing" if t not in there else f"dropped: {why.get(t, 'unknown')}" if t in came else "undetermined", t.isoformat()]
               for t, what in want.items()]
    out = {"day": d.isoformat(), "half": close_time(d) == EARLY, "minutes": minutes, "bars": sum(t.date() == d for t in there),
           "undetermined": sum(t.date() == d and t not in came for t in there), "own": all(s == "ok" for w, s, _ in minutes if w != "close")}
    end = datetime.combine(d, close_time(d))
    for bot in BOTS:
        if not out["bars"]:
            out[bot] = False                                     # nothing to replay
            continue
        said, _ = decisions.differences(d.isoformat(), NoiseBoundaryMomentum(allow_short=True), bars, story(bot, d), datetime.fromisoformat, end, BarFilter())
        out[bot] = not any(x.startswith("decisions_not_replayed") for x in said)
    return out


def summary(rows: list[dict], unread: int) -> dict:
    """Counts only."""
    kinds = {w: Counter(s for r in rows for what, s, _ in r["minutes"] if what == w) for w in ("open", "bell", "close")}
    length = lambda r: 210 if r["half"] else 390  # noqa: E731
    return {"sessions": len(rows) + unread, "unread": unread, "read": len(rows), "own": sum(r["own"] for r in rows),
            **{b: sum(r[b] for r in rows) for b in BOTS}, "minutes": {w: dict(sorted(c.items())) for w, c in kinds.items()},
            "minutes_without_a_bar": sum(length(r) - r["bars"] for r in rows), "undetermined_minutes": sum(r["undetermined"] for r in rows),
            "sessions_without_a_gap": sum(r["bars"] == length(r) for r in rows)}


def patiently(getter, wait=clock.sleep, tries: int = 5):
    """Asks again after a refusal that may pass; any other error is raised at once."""
    def get(url: str, headers: dict) -> dict:
        for i in range(tries):
            try:
                return getter(url, headers)
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500 or i == tries - 1:
                    raise
            except OSError:
                if i == tries - 1:
                    raise
            wait(15 * (i + 1))
    return get


def months(first: date, last: date) -> list[tuple[date, date]]:
    out, a = [], first
    while a <= last:
        nxt = (a.replace(day=1) + timedelta(days=32)).replace(day=1)
        out.append((a, min(last, nxt - timedelta(days=1))))
        a = nxt
    return out


def read(key: str, secret: str, first: date, last: date, getter) -> tuple[dict[date, list], set[date], list[str]]:
    """({day: its bars}, the days of the months that could not be read completely, the kinds of error)."""
    days, unread, errors = {}, set(), []
    for a, b in months(first, last):
        span = [datetime.combine(x, t, NY).astimezone(timezone.utc) for x, t in ((a, time(0)), (b, time(23, 59)))]
        try:
            got = live_bars(SYMBOL, *span, key, secret, getter=getter)
            if not got:
                raise RuntimeError("a month without a bar")
        except Exception as e:  # noqa: BLE001 counted, never taken for silence of the market
            errors.append(type(e).__name__)
            unread |= {a + timedelta(days=i) for i in range((b - a).days + 1)}
            continue
        for x in got:
            days.setdefault(x.ts.date(), []).append(x)
    return days, unread, errors


def traded(minute: datetime, key: str, secret: str, getter) -> bool:
    """Has IEX's history any trade in that minute (New York)? Every page is read; an answer without the field is an error."""
    if not key.startswith("PK"):
        raise LiveTradingBlocked("data download needs an Alpaca paper key (PK...)")
    a = minute.replace(tzinfo=NY).astimezone(timezone.utc)
    q = {"symbols": SYMBOL, "feed": "iex", "start": f"{a:%Y-%m-%dT%H:%M}:00Z", "end": f"{a:%Y-%m-%dT%H:%M}:59.999999999Z", "limit": 10000, "sort": "asc"}
    found, token, seen = False, None, set()
    while True:
        page = getter(TRADES_URL + "?" + urllib.parse.urlencode({**q, **({"page_token": token} if token else {})}), {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        if "trades" not in page:
            raise RuntimeError("an answer without trades")
        found = found or bool((page["trades"] or {}).get(SYMBOL))
        token = next_token(page, seen)
        if not token:
            return found


def lost_by(r: dict, by_day: dict[date, dict]) -> str:
    """Why was the flat bot of this session not judged: the states of the minutes of its own and of its warm-up."""
    d = date.fromisoformat(r["day"])
    before = [by_day[x] for x in trading_days(d - timedelta(days=60), d - timedelta(days=1))[-14:] if x in by_day]
    own = {s.split(":")[0] for w, s, _ in r["minutes"] if w != "close"} - {"ok"}
    past = {s.split(":")[0] for i, x in enumerate(before) for w, s, _ in x["minutes"] if w != "close" or i == len(before) - 1} - {"ok"}
    where = "own and warm-up" if own and past else "own" if own else "warm-up" if past else "other"
    return f"{where}: {' + '.join(sorted(own | past)) or 'not explained by a needed minute'}"


def _one(job):
    return session(*job)


def measure(key: str, secret: str, first: date = FIRST, last: date = LAST, getter=_get, workers: int = 1, wait=clock.sleep) -> dict:
    get = patiently(getter, wait)
    days, unread, errors = read(key, secret, first - timedelta(days=WARMUP), last, get)
    want, jobs, left = trading_days(first, last), [], []
    for d in want:
        window = [d - timedelta(days=i) for i in range(WARMUP, -1, -1)]
        if unread & set(window):
            left.append(d)
        else:
            jobs.append((d, [b for x in window for b in days.get(x, [])]))
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            rows = list(pool.map(_one, jobs, chunksize=8))
    else:
        rows = [_one(j) for j in jobs]
    gone = sorted(datetime.fromisoformat(t) for r in rows for _, s, t in r["minutes"] if s == "missing")
    evidence = Counter()
    for m in gone[:ASK_AT_MOST]:
        try:
            evidence["trades in the history" if traded(m, key, secret, get) else "no trade in the history"] += 1
        except Exception as e:  # noqa: BLE001
            evidence[f"not answered: {type(e).__name__}"] += 1
        wait(0.35)                                               # the free plan allows 200 requests a minute
    evidence["not asked"] += len(gone[ASK_AT_MOST:])
    by_day = {date.fromisoformat(r["day"]): r for r in rows}
    group = lambda f: summary([r for r in rows if f(date.fromisoformat(r["day"]))], sum(map(f, left)))  # noqa: E731
    half = lambda d: close_time(d) == EARLY  # noqa: E731
    raw = hashlib.sha256()
    for d in sorted(days):
        for b in days[d]:
            raw.update(f"{b.ts.isoformat()},{b.open},{b.high},{b.low},{b.close},{b.volume}\n".encode())
    here = os.path.dirname(os.path.abspath(__file__))
    prints = {}
    for name in CODE:
        with open(os.path.join(here, name), "rb") as f:
            prints[name] = hashlib.sha256(f.read()).hexdigest()
    return {"note": "history read again now, not what the bot received live; counts only; no strategy result", "symbol": SYMBOL, "feed": "iex", "sample": [first.isoformat(), last.isoformat()],
            "commit": os.environ.get("GITHUB_SHA"), "code_sha256": prints, "bars_sha256": raw.hexdigest(), "read_errors": dict(Counter(errors)),
            "full_days": group(lambda d: not half(d)), "half_days": group(half),
            "full_days_by_year": {str(y): group(lambda d, y=y: d.year == y and not half(d)) for y in range(first.year, last.year + 1)},
            "flat_lost_by": dict(sorted(Counter(lost_by(r, by_day) for r in rows if not r["flat"]).items())),
            "missing_needed_minutes": dict(evidence)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    if not key or not secret:
        print("ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET not set; nothing measured.", file=sys.stderr)
        return 2
    out = measure(key, secret, workers=os.cpu_count() or 1)
    write_json(a.out, out, indent=1)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
