"""Market vs marketable limit vs passive limit, on the same decisions (descriptive).

To measure execution alone, every sampled minute is traded both ways (long and short):
the direction then cancels, and what is left is what each order type costs or earns,
adverse selection included. All prices come from minute bars and the measured national
half-spread ``hs`` (bps), one number or a function of the last finished bar; fills are judged
conservatively:

- market: fill at the open of bar t+1 plus hs + slippage (the backtester's fill).
- marketable limit: limit at the decision close plus hs (buy). Fills like a market order
  if the next open is within the limit, else during bar t+1 at the limit if the bar
  trades back to it (its low + hs <= limit); otherwise missed.
- passive limit: rest at the decision close minus hs (buy at the bid), for up to
  ``window`` minutes. Fills only when a later bar trades strictly through it
  (low < limit), at the limit: the half-spread is earned, but fills come when the price
  is moving against the order.
- passive_touch: the same order, filled as soon as a bar touches the limit. Minute bars do not show
  the queue: ``passive`` is the last place in it (a trade through the price has filled everybody
  there), ``passive_touch`` the first. A real order lies between the two rows; neither is a forecast.

The spread is not constant, so the study runs three times: the measured median (``rows``), a spread
that widens with the last bar's range (``range``: never under the median) and the measured 90th
percentile (``p90``). A conclusion that holds in one of them only is about the spread, not the order.

Caveat: a bar only says that the price went below the limit, not how far it was when the
order filled, so a passive fill is charged the move to the bar's close: pessimistic by
about one tick on real bars (0.15 bps on QQQ), more on coarse synthetic bars.

Every filled entry exits with a market order h minutes after the fill (same session). Fees and borrowed
shares are the same for every order type and are not charged: this compares orders, it does not earn.
Reported per order type, h and window: fill rate, mean net bps per filled trade, net bps
per decision (missed = 0), and for missed decisions what a market order would have made.

    python -m trading.execution --csv-dir data/cache --symbols SPY,QQQ,IWM --calibration sip-calibration.json
"""

from __future__ import annotations

import argparse
import json
import os

from .atomic import write_json
from .costs import BORROW_ANNUAL
from .data import load_csv, provenance
from .hours import regular
from .horizon import NBBO_SLIPPAGE_BPS, sessions
from .models import Bar

HORIZONS = (1, 5, 15, 30, 60)
WINDOWS = (1, 3, 5)


def _exit(s: list[Bar], i: int, h: int):
    """Index of the bar whose open is the exit, h minutes after a fill during bar i."""
    j = i + h
    return j if j < len(s) else None


def by_range(median: float, frac: float):
    """Half-spread (bps) after a bar: ``frac`` of its high-low range, never under the median."""
    return lambda b: max(median, frac * (b.high - b.low) / b.close * 1e4)


def trade_one(s: list[Bar], t: int, side: int, kind: str, h: int, hs, slip: float, window: int):
    """Net bps of one decision at the close of bar t, or None when not filled (or when
    the exit falls outside the session). ``hs``: bps, or a function of the bar before the fill."""
    c, spread = s[t].close, hs if callable(hs) else lambda b: hs
    hs = spread(s[t])
    if t + 1 >= len(s):
        return None
    if kind == "market":
        entry, fill_bar = s[t + 1].open * (1 + side * (hs + slip) / 1e4), t + 1
    elif kind == "marketable":
        limit = c * (1 + side * hs / 1e4)
        o = s[t + 1].open * (1 + side * hs / 1e4)
        if (o - limit) * side <= 0:
            entry, fill_bar = o, t + 1
        else:
            b = s[t + 1]
            touch = (b.low * (1 + hs / 1e4) <= limit) if side > 0 else (b.high * (1 - hs / 1e4) >= limit)
            if not touch:
                return None
            entry, fill_bar = limit, t + 1
    else:                                   # passive, passive_touch
        reach = 1e-9 if kind == "passive_touch" else 0.0
        limit = c * (1 - side * hs / 1e4)
        entry = fill_bar = None
        for k in range(t + 1, min(len(s), t + 1 + window)):
            b = s[k]
            if (side > 0 and b.low < limit + reach) or (side < 0 and b.high > limit - reach):
                entry, fill_bar = limit, k
                break
        if entry is None:
            return None
    j = _exit(s, fill_bar, h)
    if j is None:
        return None
    exit_px = s[j].open * (1 - side * (spread(s[j - 1]) + slip) / 1e4)
    return side * (exit_px / entry - 1) * 1e4


def study(bars: list[Bar], hs, slip: float = NBBO_SLIPPAGE_BPS, horizons=HORIZONS, windows=WINDOWS,
          every: int = 5, first: int = 15, last: int = 330) -> list[dict]:
    acc: dict = {}
    for s in sessions(bars):
        for t in range(first, min(last + 1, len(s) - 1), every):
            for h in horizons:
                mkt = {side: trade_one(s, t, side, "market", h, hs, slip, 1) for side in (1, -1)}
                for kind, wins in (("market", (1,)), ("marketable", (1,)), ("passive", windows), ("passive_touch", windows)):
                    for w in wins:
                        a = acc.setdefault((kind, h, w), {"n": 0, "filled": 0, "net": 0.0, "missed_mkt": 0.0, "missed": 0})
                        for side in (1, -1):
                            if mkt[side] is None:
                                continue          # same decisions for every order type
                            r = mkt[side] if kind == "market" else trade_one(s, t, side, kind, h, hs, slip, w)
                            a["n"] += 1
                            if r is None:
                                a["missed"] += 1
                                a["missed_mkt"] += mkt[side]
                            else:
                                a["filled"] += 1
                                a["net"] += r
    rows = []
    for (kind, h, w), a in sorted(acc.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2])):
        if not a["n"]:
            continue
        rows.append({"order": kind, "h_min": h, "window_min": w if kind.startswith("passive") else None, "decisions": a["n"],
                     "fill_rate": round(a["filled"] / a["n"], 4),
                     "net_bps_per_fill": round(a["net"] / a["filled"], 3) if a["filled"] else None,
                     "net_bps_per_decision": round(a["net"] / a["n"], 3),
                     "missed_market_bps": round(a["missed_mkt"] / a["missed"], 3) if a["missed"] else None})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY,QQQ,IWM")
    ap.add_argument("--calibration", required=True, help="JSON from trading.calibrate --feed sip")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    with open(a.calibration, encoding="utf-8") as f:
        cal = json.load(f)
    res = {}
    for sym in a.symbols.split(","):
        q, frac = cal[sym]["half_spread_bps"], cal[sym]["spread_over_range"]["p50"]
        bars = regular(load_csv(os.path.join(a.csv_dir, f"{sym}.csv"), sym))
        cases = {"rows": q["p50"], "range": by_range(q["p50"], frac), "p90": q["p90"]}
        res[sym] = {"data": provenance(os.path.join(a.csv_dir, f"{sym}.csv")), "borrow_bps_per_short_not_charged": round(BORROW_ANNUAL / 360 * 1e4, 3), "half_spread_bps_p50": q["p50"], "half_spread_bps_p90": q["p90"], "spread_over_range_p50": frac,
                    **{k: study(bars, hs) for k, hs in cases.items()}}
        for k, what in (("rows", f"p50 {q['p50']} bps"), ("range", f"{frac} of the last bar's range, at least p50"), ("p90", f"p90 {q['p90']} bps")):
            print(f"\n## {sym}: national half-spread {what} (+{NBBO_SLIPPAGE_BPS} bps slippage on market fills)")
            print("order           h  window  fill_rate  net/fill  net/decision  missed(market)")
            for r in res[sym][k]:
                print(f"{r['order']:<14} {r['h_min']:>3}  {r['window_min'] or '-':>6}  {r['fill_rate']:>9}  "
                      f"{r['net_bps_per_fill']!s:>8}  {r['net_bps_per_decision']:>12}  {r['missed_market_bps']!s:>14}")
    if a.out:
        write_json(a.out, res, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
