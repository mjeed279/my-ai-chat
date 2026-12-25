"""Calibrate the dynamic cost model from free quotes (read-only, paper keys).

For sampled minutes it compares the quoted IEX half-spread with the previous
minute's high-low range from the bar cache, and prints conservative parameters:

    python -m trading.calibrate --csv-dir data/cache --symbols SPY,QQQ,IWM --days 15
    python -m trading.calibrate --feed sip --csv-dir data/cache --symbols SPY,QQQ,IWM --days 30

feed iex: IEX top-of-book, usually wider than the national best bid and offer, so it
overstates real costs. feed sip: the national best bid and offer (free history older
than 15 minutes), 10-second windows at 13 times a day; compare it with SIP bars.

A window counts only when it was read to its last page. With too few windows there is no suggestion
at all (``suggest`` is null and the exit code 1): no data must never look like a free market.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time as _time
import urllib.parse
from datetime import datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from .alpaca_data import _get, next_token
from .data import load_csv, provenance
from .hours import regular
from .guard import LiveTradingBlocked

QUOTES_URL = "https://data.alpaca.markets/v2/stocks/quotes"
NY, UTC = ZoneInfo("America/New_York"), ZoneInfo("UTC")
SAMPLE_TIMES = [time(9, 45), time(10, 30), time(12, 0), time(14, 0), time(15, 30)]
SIP_TIMES = [time(9, 35)] + [time(h, m) for h in range(10, 16) for m in (0, 30)]

MIN_SAMPLES, MIN_SHARE, MAX_PAGES = 10, 0.8, 20      # windows needed: this many, and this part of those asked for


class Incomplete(RuntimeError):
    """The quotes of a window could not be read to the end."""


def quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    i = min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))
    return xs[i]


def half_spreads_bps(quotes: list[dict]) -> list[float]:
    out = []
    for q in quotes:
        bid, ask = q.get("bp") or 0, q.get("ap") or 0
        if type(bid) in (int, float) and type(ask) in (int, float) and math.isfinite(ask) and ask > bid > 0:
            out.append((ask - bid) / ((ask + bid) / 2) / 2 * 1e4)
    return out


def fetch_quotes(symbol, start_local: datetime, minutes: int, key, secret, getter=_get, max_pages=MAX_PAGES,
                 pause: float = 0.4, feed: str = "iex", seconds: int | None = None):
    if not key or not key.startswith("PK"):
        raise LiveTradingBlocked("calibration needs an Alpaca paper key (PK...)")
    start = start_local.replace(tzinfo=NY).astimezone(UTC)
    q = {"symbols": symbol, "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
         "end": (start + (timedelta(seconds=seconds) if seconds else timedelta(minutes=minutes))).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "feed": feed, "limit": 10000}
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    rows, seen = [], set()
    for _ in range(max_pages):
        if getter is _get:
            _time.sleep(pause)   # stay under the free data plan's request rate
        page = getter(QUOTES_URL + "?" + urllib.parse.urlencode(q), headers)
        if not isinstance(page, dict) or "quotes" not in page:
            raise Incomplete("an answer without quotes")
        rows += (page["quotes"] or {}).get(symbol) or []
        try:
            token = next_token(page, seen)
        except RuntimeError as e:
            raise Incomplete(str(e)) from None
        if not token:
            return rows
        q["page_token"] = token
    raise Incomplete(f"more than {max_pages} pages")


def calibrate(bars, symbol, key, secret, days=15, seed=0, getter=_get, feed="iex") -> dict:
    by_ts = {b.ts: b for b in bars if b.symbol == symbol}
    sessions = sorted({b.ts.date() for b in by_ts.values()})
    rng = random.Random(seed)
    picked = sorted(rng.sample(sessions, min(days, len(sessions))))
    spreads, ratios, ranges = [], [], []
    windows = incomplete = empty = 0
    for d in picked:
        for t in (SIP_TIMES if feed == "sip" else SAMPLE_TIMES):
            ts = datetime.combine(d, t)
            prev = by_ts.get(ts - timedelta(minutes=1))
            if prev is None or prev.close <= 0:              # after an early close, or a minute without a trade
                continue
            windows += 1
            try:
                hs = half_spreads_bps(fetch_quotes(symbol, ts, 1, key, secret, getter, feed=feed,
                                                   seconds=10 if feed == "sip" else None))
            except Incomplete:
                incomplete += 1
                continue
            if not hs:
                empty += 1
                continue
            m = median(hs)
            rng_bps = (prev.high - prev.low) / prev.close * 1e4
            spreads.append(m)
            ranges.append(rng_bps)
            if rng_bps > 0:
                ratios.append(m / rng_bps)
    floor = 0.0 if feed == "sip" else 1.0
    enough = len(spreads) >= max(MIN_SAMPLES, MIN_SHARE * windows) and bool(ratios)
    return {
        "symbol": symbol, "feed": feed, "samples": len(spreads), "sessions": len(picked),
        "windows": windows, "windows_incomplete": incomplete, "windows_without_quotes": empty, "status": "ok" if enough else "insufficient",
        "half_spread_bps": {"p50": quantile(spreads, .5), "p75": quantile(spreads, .75), "p90": quantile(spreads, .9)},
        "prev_range_bps": {"p50": quantile(ranges, .5), "p90": quantile(ranges, .9)},
        "spread_over_range": {"p50": quantile(ratios, .5), "p75": quantile(ratios, .75)},
        # conservative suggestions: upper quartiles, never below the fixed floors
        "suggest": {"half_spread_bps": max(floor, quantile(spreads, .75)),
                    "spread_range_frac": quantile(ratios, .75)} if enough else None,
    }


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY")
    ap.add_argument("--days", type=int, default=15)
    ap.add_argument("--feed", choices=["iex", "sip"], default="iex")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    out = {s: {**calibrate(regular(load_csv(os.path.join(a.csv_dir, f"{s}.csv"), s)), s, key, secret, a.days, feed=a.feed), "data": provenance(os.path.join(a.csv_dir, f"{s}.csv"))}
           for s in a.symbols.split(",")}
    ap_out = getattr(a, "out", None)
    if ap_out:
        with open(ap_out, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    sys.exit(0 if all(r["status"] == "ok" for r in main().values()) else 1)
