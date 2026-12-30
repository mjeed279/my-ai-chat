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
- the longest silences of trades, and of trades and quotes together; trades whose venue and id came before.

    python -m trading.quote_quality --out quality.json
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np

from .alpaca_data import next_token
from .flow import DATA, Client, _ns, _rfc, market_busy, session_open_ns

SYMBOLS = ("SPY", "QQQ", "IWM")
DAYS = (date(2021, 3, 10), date(2021, 6, 9), date(2021, 10, 13))      # ordinary full sessions, fixed in advance
SESSION_NS = 390 * 60 * 10**9
GRID_NS = 10**8
WINDOW, STEP = 3000, 20                                               # snapshots: 5 minutes, every 2 s
KINDS = ("no_price", "empty", "locked", "crossed")
SILENCES_MS = (250, 1000, 5000)


def defects(bid, ask, bs, as_) -> np.ndarray:
    """0 = usable, otherwise 1 + the index in ``KINDS``; the first that fits."""
    return np.select([~((bid > 0) & (ask > 0)), ~((bs > 0) & (as_ > 0)), bid == ask, bid > ask], [1, 2, 3, 4], 0)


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
    windows = np.zeros(max(len(grid) - WINDOW, 0), dtype=bool)
    for k in range(0, WINDOW + 1, STEP):
        windows |= hit[k:k + len(windows)]
    ms = lambda x: round(float(x) / 1e6, 3)  # noqa: E731
    return {"quotes": len(t), **{k: int((kind == n + 1).sum()) for n, k in enumerate(KINDS)},
            "same_time": int(len(t) - len(at)),
            "bad_ms": ms(span[bad].sum()), "episodes": len(episodes),
            "episode_ms_median": ms(np.median(episodes)) if len(episodes) else None,
            "episode_ms_max": ms(episodes.max()) if len(episodes) else None,
            "first_bad_s": round(float(at[bad][0]) / 1e9, 3) if bad.any() else None,
            "snapshots": int(seen.sum()), "bad_snapshots": int(hit.sum()),
            "windows": len(windows), "bad_windows": int(windows.sum())}


def silences(t: np.ndarray, end: int = SESSION_NS) -> dict:
    gap = np.diff(np.r_[0, np.sort(t), end]) / 1e6
    return {"max_ms": round(float(gap.max()), 3), **{f"over_{m}_ms": int((gap > m).sum()) for m in SILENCES_MS}}


def pages(client: Client, kind: str, symbol: str, day: date):
    """One page at a time: a day of quotes is millions of rows. The first instant after 16:00 is left out."""
    a, token, seen = session_open_ns(day), None, set()
    while True:
        q = {"symbols": symbol, "start": _rfc(a), "end": _rfc(a + SESSION_NS - 1), "feed": "sip", "limit": 10000, "sort": "asc"}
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
        ids += [(r.get("x"), r.get("i")) for r in rows]
    q, k, t = np.concatenate(qt), np.concatenate(kinds), np.concatenate(tt)
    back = int((np.diff(q) < 0).sum())
    order = np.argsort(q, kind="stable")
    return {"symbol": symbol, "day": str(day), "out_of_order": back, **quote_report(q[order], k[order]),
            "trades": len(t), "repeated_trade_ids": len(ids) - len(set(ids)),
            "trade_silence": silences(t), "any_silence": silences(np.r_[q, t])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if market_busy():
        print("the market is open: the paper runner needs the request budget")
        return 1
    client = Client(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""))
    out = []
    with ThreadPoolExecutor(len(SYMBOLS)) as pool:
        for r in pool.map(lambda x: symbol_day(client, *x), [(s, d) for d in DAYS for s in SYMBOLS]):
            out.append(r)
            print(json.dumps(r), flush=True)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump({"source": "Alpaca SIP, trading/quote_quality.py", "rows": out}, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
