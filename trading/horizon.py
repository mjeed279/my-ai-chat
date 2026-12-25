"""Can short holding periods pay for themselves? A descriptive study, not a strategy.

For each holding period h (minutes) and time of day, with fills as in the backtester
(enter at the open of bar t+1, exit at the open of bar t+1+h, same session):

- move_bps: mean |return| over the holding period, the most any signal could earn
  per trade if it always knew the direction;
- cost_bps: round trip from the cost model (entry and exit, each priced from the bar
  before the fill, size = ``notional`` dollars) plus sell-side fees of the day. A short would pay
  ``borrow_bps_per_short_not_charged`` more: the study asks about both directions together;
- oracle_bps = move - cost: negative means even perfect direction loses;
- need_hit: directional accuracy needed to break even when wins and losses have the
  mean size, (1 + cost/move) / 2;
- base_hit: accuracy of the simplest free predictor (the sign of the last h minutes),
  and lag1_ac: autocorrelation of one-minute returns (momentum > 0 > mean reversion).

Nothing is fitted, so it is not a trial and does not move the deflated Sharpe bar.

    python -m trading.horizon --csv-dir data/cache --symbols SPY,QQQ,IWM --costs dynamic
    python -m trading.horizon --csv-dir data/cache --costs calibrated --calibration sip-calibration.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections import defaultdict
from datetime import time

from .atomic import write_json
from .costs import BORROW_ANNUAL, DYNAMIC, CostModel
from .data import load_csv, provenance
from .hours import regular
from .models import Bar

HORIZONS = (1, 2, 3, 5, 10, 15, 30, 60)
BUCKETS = (("open_30m", time(9, 30), time(10, 0)), ("morning", time(10, 0), time(12, 0)),
           ("midday", time(12, 0), time(14, 0)), ("afternoon", time(14, 0), time(15, 30)),
           ("close_30m", time(15, 30), time(16, 0)))
FIXED = CostModel()
NBBO_SLIPPAGE_BPS = 0.25       # cushion on top of the measured national half-spread


def calibrated(cal: dict) -> CostModel:
    """Cost model from ``trading.calibrate --feed sip`` output for one symbol: the upper
    quartile of the national half-spread, the upper quartile of spread/range, impact as
    in DYNAMIC with SIP volume (the whole market)."""
    sug = cal["suggest"]
    return CostModel(half_spread_bps=sug["half_spread_bps"], slippage_bps=NBBO_SLIPPAGE_BPS,
                     spread_range_frac=sug.get("spread_range_frac") or 0.0, impact_coef=0.5, volume_scale=1.0)
SWEEP_BPS = (0.5, 1, 2, 3, 5)                 # round-trip costs to test, bps


def bucket(t: time) -> str:
    return next((name for name, lo, hi in BUCKETS if lo <= t < hi), "other")


def sessions(bars: list[Bar]) -> list[list[Bar]]:
    out, cur = [], []
    for b in bars:
        if cur and b.ts.date() != cur[-1].ts.date():
            out.append(cur)
            cur = []
        cur.append(b)
    if cur:
        out.append(cur)
    return out


def _fee_bps(cost: CostModel, qty: int, price: float) -> float:
    return cost.fees(-1, qty, price) / (qty * price) * 1e4 if qty and price else 0.0


def study(bars: list[Bar], cost: CostModel, horizons=HORIZONS, notional: float = 5000.0) -> dict:
    acc = defaultdict(lambda: {"n": 0, "move": 0.0, "cost": 0.0, "hit": 0, "hit_n": 0})
    r1_pairs = [0.0, 0.0, 0.0, 0]          # sum x*y, sum x^2, sum y^2, n (one-minute returns)
    for s in sessions(bars):
        today = cost.on(s[0].ts.date()) if hasattr(cost, "on") else cost         # the fees of that day
        opens = [b.open for b in s]
        for i in range(1, len(s)):
            if s[i - 1].close > 0 and s[i].close > 0 and i >= 2:
                x = s[i - 1].close / s[i - 2].close - 1
                y = s[i].close / s[i - 1].close - 1
                r1_pairs[0] += x * y
                r1_pairs[1] += x * x
                r1_pairs[2] += y * y
                r1_pairs[3] += 1
        for t in range(len(s)):
            for h in horizons:
                e, x = t + 1, t + 1 + h
                if x >= len(s) or opens[e] <= 0:
                    continue
                move = abs(opens[x] / opens[e] - 1) * 1e4
                qty = max(1, math.floor(notional / opens[e]))
                c = today.cost_bps(s[t], qty) + today.cost_bps(s[x - 1], qty) + _fee_bps(today, qty, opens[x])
                for key in ((h, "all"), (h, bucket(s[e].ts.time()))):
                    a = acc[key]
                    a["n"] += 1
                    a["move"] += move
                    a["cost"] += c
                    if t - h >= 0 and s[t - h].close > 0:
                        past = s[t].close / s[t - h].close - 1          # known at the signal
                        fut = opens[x] / opens[e] - 1
                        if past and fut:
                            a["hit_n"] += 1
                            a["hit"] += (past > 0) == (fut > 0)
    rows = []
    for (h, b), a in sorted(acc.items(), key=lambda kv: (kv[0][0], kv[0][1] != "all", kv[0][1])):
        if not a["n"]:
            continue
        move, c = a["move"] / a["n"], a["cost"] / a["n"]
        rows.append({"h_min": h, "bucket": b, "n": a["n"], "move_bps": round(move, 2), "cost_bps": round(c, 2),
                     "oracle_bps": round(move - c, 2),
                     "need_hit": round(min(1.0, (1 + c / move) / 2), 3) if move > 0 else None,
                     "base_hit": round(a["hit"] / a["hit_n"], 3) if a["hit_n"] else None})
    sxy, sxx, syy, n = r1_pairs
    ac = sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None
    # The verdict should not rest on one cost model: break-even accuracy for a range of
    # round-trip costs, from a tight national spread to our conservative models.
    sweep = [{"h_min": r["h_min"], **{f"need_hit_at_{c}bps": round(min(1.0, (1 + c / r["move_bps"]) / 2), 3)
                                      for c in SWEEP_BPS}}
             for r in rows if r["bucket"] == "all" and r["move_bps"] > 0]
    return {"rows": rows, "sweep": sweep, "lag1_ac": None if ac is None else round(ac, 4), "one_min_returns": n}


def table(rows: list[dict], bucket_name: str = "all") -> str:
    lines = ["h_min  move_bps  cost_bps  oracle_bps  need_hit  base_hit"]
    for r in rows:
        if r["bucket"] == bucket_name:
            lines.append(f"{r['h_min']:>5}  {r['move_bps']:>8}  {r['cost_bps']:>8}  {r['oracle_bps']:>10}  "
                         f"{r['need_hit']!s:>8}  {r['base_hit']!s:>8}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY,QQQ,IWM")
    ap.add_argument("--costs", choices=["dynamic", "fixed", "calibrated"], default="dynamic")
    ap.add_argument("--calibration", help="JSON from trading.calibrate --feed sip (for --costs calibrated)")
    ap.add_argument("--notional", type=float, default=5000.0)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    cal = json.load(open(a.calibration, encoding="utf-8")) if a.calibration else {}
    res = {}
    for sym in a.symbols.split(","):
        cost = calibrated(cal[sym]) if a.costs == "calibrated" else (DYNAMIC if a.costs == "dynamic" else FIXED)
        bars = regular(load_csv(os.path.join(a.csv_dir, f"{sym}.csv"), sym))
        res[sym] = {"data": provenance(os.path.join(a.csv_dir, f"{sym}.csv")), "borrow_bps_per_short_not_charged": round(BORROW_ANNUAL / 360 * 1e4, 3), **study(bars, cost, notional=a.notional)}
        print(f"\n## {sym} ({a.costs} costs, {len(bars)} bars, lag-1 autocorrelation {res[sym]['lag1_ac']})")
        print(table(res[sym]["rows"]))
        print("\nbreak-even accuracy by round-trip cost (bps):")
        print("h_min  " + "  ".join(f"{c:>5}" for c in SWEEP_BPS))
        for w in res[sym]["sweep"]:
            print(f"{w['h_min']:>5}  " + "  ".join(f"{w[f'need_hit_at_{c}bps']:>5}" for c in SWEEP_BPS))
        print("\nby time of day, h = 5 min:")
        for r in res[sym]["rows"]:
            if r["h_min"] == 5 and r["bucket"] != "all":
                print(f"  {r['bucket']:<10} move {r['move_bps']:>6}  cost {r['cost_bps']:>6}  "
                      f"oracle {r['oracle_bps']:>6}  need_hit {r['need_hit']}  base_hit {r['base_hit']}")
    if a.out:
        write_json(a.out, res, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
