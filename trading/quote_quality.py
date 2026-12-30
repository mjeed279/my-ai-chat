"""How often is the SIP best bid/offer not a price? Counts on fixed past days, paper research only.

A quote with bid = ask (locked), bid > ask (crossed), or no size or price on a side cannot be traded as
it stands. A study that refuses a day because of one such quote needs to know how many days are left,
so this counts them on days that were fixed before the first look. No return, signal or profit is
computed, and no price is printed.

Per symbol and day, 09:30 to 16:00 New York:

- quotes by defect, and how many share their time with the quote before (order inside a tie is unknown);
- the time under a defect: from a defective time stamp to the next one (a tie counts if any member is bad);
- the 100 ms snapshots that rest on a defect, and the share of 5-minute windows (151 snapshots, 2 s apart)
  that hold at least one;
- the same snapshots and windows for each defect alone (a tie counts for every defect in it);
- the longest silences of trades, and of trades and quotes together;
- trades whose venue and id came before: the same print again, or another print under a used id.

With ``--silence-days``, only silences, on the second Wednesday of the other months of 2021. Trades and quotes
together are never silent for longer than trades alone, so every joint silence over 5 s lies inside a trade
silence over 5 s: only the quotes inside those are read. ``joint_silence`` counts exactly what is over 5 s;
its ``max_ms`` is the day's longest only when it is over 5 s, otherwise the day's longest is at most 5 s.

    python -m trading.quote_quality --out quality.json
    python -m trading.quote_quality --silence-days --out quality.json
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np

from .alpaca_data import next_token
from .flow import DATA, Client, _ns, _rfc, market_busy, session_open_ns

SYMBOLS = ("SPY", "QQQ", "IWM")
DAYS = (date(2021, 3, 10), date(2021, 6, 9), date(2021, 10, 13))      # ordinary full sessions, fixed in advance
# Fixed on 2026-12-30 before the first look: the second Wednesday of every month without the days above. All full sessions.
SILENCE_DAYS = tuple(d for d in (date(2021, m, 8 + (2 - date(2021, m, 1).weekday()) % 7) for m in range(1, 13)) if d not in DAYS)
SESSION_NS = 390 * 60 * 10**9
GRID_NS = 10**8
WINDOW, STEP = 3000, 20                                               # snapshots: 5 minutes, every 2 s
KINDS = ("no_price", "empty", "locked", "crossed")
SILENCES_MS = (250, 1000, 5000, 15000)
JOINT_MS = 5000                                                       # the limit on quotes and trades together


def defects(bid, ask, bs, as_) -> np.ndarray:
    """0 = usable, otherwise 1 + the index in ``KINDS``; the first that fits."""
    return np.select([~((bid > 0) & (ask > 0)), ~((bs > 0) & (as_ > 0)), bid == ask, bid > ask], [1, 2, 3, 4], 0)


def windows_hit(hit: np.ndarray) -> int:
    """5-minute windows with at least one marked snapshot."""
    windows = np.zeros(max(len(hit) - WINDOW, 0), dtype=bool)
    for k in range(0, WINDOW + 1, STEP):
        windows |= hit[k:k + len(windows)]
    return int(windows.sum())


def repeats(rows: list) -> dict:
    """``rows``: (venue, id, time, price, size, everything else), in the order received.

    Every row whose (venue, id) came before is one of: the same row again, the same time, price and size with
    other fields, or another print. ``left_by_key`` counts the rows that a longer key would still call repeated.
    """
    ids, prints, full = {}, set(), set()
    out = {"identical": 0, "same_print": 0, "other_print": 0}
    venues, differs, gaps = Counter(), Counter(), []
    for row in rows:
        first = ids.get(row[:2])
        if first is None:
            ids[row[:2]] = row
        else:
            venues[str(row[0])] += 1
            if row in full:
                out["identical"] += 1
            elif row[:5] in prints:
                out["same_print"] += 1
            else:
                out["other_print"] += 1
                differs["+".join(n for n, a, b in zip(("time", "price", "size"), first[2:5], row[2:5]) if a != b)] += 1
                gaps.append(abs(row[2] - first[2]) / 1e6)
        prints.add(row[:5])
        full.add(row)
    n = len(rows)
    return {**out, "by_venue": dict(venues.most_common()), "other_print_differs_in": dict(differs.most_common()),
            "other_print_gap_ms_median": round(float(np.median(gaps)), 3) if gaps else None,
            "left_by_key": {"venue_id": n - len(ids), "venue_id_time": n - len({x[:3] for x in rows}),
                            "venue_id_time_price_size": n - len(prints), "whole_row": n - len(full)}}


def quote_report(t: np.ndarray, kind: np.ndarray, end: int = SESSION_NS) -> dict:
    """``t``: nanoseconds after the open, in time order, all inside the session."""
    if len(t) == 0:
        return {"quotes": 0}
    if (np.diff(t) < 0).any() or t[0] < 0 or t[-1] > end:
        raise ValueError("quotes out of order or outside the session")
    first = np.flatnonzero(np.diff(t, prepend=-1))                    # start of every tie
    at, bad = t[first], np.maximum.reduceat(kind, first) > 0
    span = np.diff(at, append=end)
    edge = np.diff(np.r_[False, bad, False].astype(int))
    begin, stop = np.flatnonzero(edge == 1), np.flatnonzero(edge == -1)
    times = np.r_[at, end]
    episodes = times[stop] - times[begin]
    grid = np.arange(0, end + 1, GRID_NS)
    i = np.searchsorted(at, grid, side="right") - 1
    seen, hit = i >= 0, (i >= 0) & bad[np.maximum(i, 0)]
    alone = {}
    for n, k in enumerate(KINDS):
        one = seen & np.maximum.reduceat(kind == n + 1, first)[np.maximum(i, 0)]
        alone[k] = {"snapshots": int(one.sum()), "windows": windows_hit(one)}
    ms = lambda x: round(float(x) / 1e6, 3)  # noqa: E731
    return {"quotes": len(t), **{k: int((kind == n + 1).sum()) for n, k in enumerate(KINDS)},
            "same_time": int(len(t) - len(at)),
            "bad_ms": ms(span[bad].sum()), "episodes": len(episodes),
            "episode_ms_median": ms(np.median(episodes)) if len(episodes) else None,
            "episode_ms_max": ms(episodes.max()) if len(episodes) else None,
            "first_bad_s": round(float(at[bad][0]) / 1e9, 3) if bad.any() else None,
            "snapshots": int(seen.sum()), "bad_snapshots": int(hit.sum()),
            "windows": max(len(grid) - WINDOW, 0), "bad_windows": windows_hit(hit), "by_kind": alone}


def silences(t: np.ndarray, end: int = SESSION_NS) -> dict:
    at = np.r_[0, np.sort(t), end]
    gap = np.diff(at) / 1e6
    return {"max_ms": round(float(gap.max()), 3), "max_from_s": round(float(at[gap.argmax()]) / 1e9, 3), **{f"over_{m}_ms": int((gap > m).sum()) for m in SILENCES_MS}}


def pages(client: Client, kind: str, symbol: str, day: date, start: int = 0, end: int = SESSION_NS - 1):
    """One page at a time: a day of quotes is millions of rows. ``start`` and ``end``: nanoseconds after the open,
    both included. The first instant after 16:00 is left out."""
    a, token, seen = session_open_ns(day), None, set()
    while True:
        q = {"symbols": symbol, "start": _rfc(a + start), "end": _rfc(a + min(end, SESSION_NS - 1)), "feed": "sip", "limit": 10000, "sort": "asc"}
        if token:
            q["page_token"] = token
        page = client.get(f"{DATA}/{kind}?" + urllib.parse.urlencode(q))
        yield (page.get(kind) or {}).get(symbol) or []
        token = next_token(page, seen)
        if not token:
            return


def symbol_day(client: Client, symbol: str, day: date) -> dict:
    a = session_open_ns(day)
    qt, kinds, tt, ids = [np.zeros(0, "int64")], [np.zeros(0, int)], [np.zeros(0, "int64")], []
    for rows in pages(client, "quotes", symbol, day):
        qt.append(_ns([r["t"] for r in rows]) - a)
        kinds.append(defects(*(np.array([r.get(k) or 0 for r in rows], dtype=float) for k in ("bp", "ap", "bs", "as"))))
    for rows in pages(client, "trades", symbol, day):
        tt.append(_ns([r["t"] for r in rows]) - a)
        ids += [(r.get("x"), r.get("i"), int(n), r.get("p"), r.get("s"),
                 json.dumps({k: v for k, v in r.items() if k not in "xitps"}, sort_keys=True)) for r, n in zip(rows, tt[-1])]
    q, k, t = np.concatenate(qt), np.concatenate(kinds), np.concatenate(tt)
    back = int((np.diff(q) < 0).sum())
    order = np.argsort(q, kind="stable")
    return {"symbol": symbol, "day": str(day), "out_of_order": back, **quote_report(q[order], k[order]),
            "trades": len(t), "repeated_trades": repeats(ids),
            "trade_silence": silences(t), "any_silence": silences(np.r_[q, t])}


def joint_silences(client: Client, symbol: str, day: date, t: np.ndarray) -> dict:
    """``t``: the day's trades. Reads the quotes inside every trade silence over ``JOINT_MS``."""
    a, at = session_open_ns(day), np.r_[0, np.sort(t), SESSION_NS]
    limit, gaps, looked, quotes = JOINT_MS * 10**6, [], 0, 0
    for i in np.flatnonzero(np.diff(at) > limit):
        lo, hi = int(at[i]), int(at[i + 1])
        q = np.concatenate([np.zeros(0, "int64"), *(_ns([r["t"] for r in rows]) - a for rows in pages(client, "quotes", symbol, day, lo, hi) if rows)])
        if len(q) and (q.min() < lo or q.max() > hi):
            raise ValueError("a quote outside the window that was asked for")
        edges = np.r_[lo, np.sort(q), hi]
        gaps += zip(np.diff(edges).tolist(), edges[:-1].tolist())
        looked, quotes = looked + 1, quotes + len(q)
    longest, start = max(gaps, default=(None, None), key=lambda g: g[0])
    return {"trade_silences_read": looked, "quotes_read": quotes, f"over_{JOINT_MS}_ms": sum(g > limit for g, _ in gaps),
            "max_ms": None if longest is None else round(longest / 1e6, 3), "max_from_s": None if start is None else round(start / 1e9, 3)}


def silence_day(client: Client, symbol: str, day: date) -> dict:
    a = session_open_ns(day)
    t = np.concatenate([np.zeros(0, "int64"), *(_ns([r["t"] for r in rows]) - a for rows in pages(client, "trades", symbol, day) if rows)])
    if len(t) == 0:
        raise ValueError(f"no trades for {symbol} on {day}")
    return {"symbol": symbol, "day": str(day), "trades": len(t), "trade_silence": silences(t), "joint_silence": joint_silences(client, symbol, day, t)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--silence-days", action="store_true", help="only silences, on SILENCE_DAYS")
    args = ap.parse_args(argv)
    count, days = (silence_day, SILENCE_DAYS) if args.silence_days else (symbol_day, DAYS)
    if market_busy():
        print("the market is open: the paper runner needs the request budget")
        return 1
    client = Client(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""))
    out = []
    with ThreadPoolExecutor(len(SYMBOLS)) as pool:
        for r in pool.map(lambda x: count(client, *x), [(s, d) for d in days for s in SYMBOLS]):
            out.append(r)
            print(json.dumps(r), flush=True)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump({"source": "Alpaca SIP, trading/quote_quality.py", "rows": out}, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
