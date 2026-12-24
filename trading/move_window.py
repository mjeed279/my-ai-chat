"""How far can the price run against us while a stop is being moved? Data only: no orders, no profit.

``exit_mode: stop`` reads a price, decides, moves the stop and sees it confirmed. If the price reaches the old
stop inside that window, the old stop may fill in part while it is replaced. This counts, on real SIP
trades of QQQ, the largest adverse move after a read, for several lengths of the window, both ways (a long's
fall, a short's rise), apart for calm and volatile moments and for the first half hour.

Counted twice: on every regular trade, and on exchange trades only. The largest numbers of the first are single
off-exchange reports far from the market (seen: 8% away in a calm second), not moves; whether one of
those can trigger a stop at the broker is not known, so neither reading is dropped.
It describes how often a distance is crossed. No distance is a guarantee: a jump has no upper bound.

    python -m trading.move_window --days 20 --end 2026-12-23 --out window.json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date

import numpy as np

from .flow import Client, market_busy, session_open_ns, trade_arrays, trading_days

WINDOWS = (0.25, 0.5, 1.0, 2.0, 5.0, 15.0)          # up to a move whose answer is lost and looked up again
GAPS = (2, 5, 10, 20, 50)                           # basis points
STEP_S, BACK_S = 10, 300
S = 10 ** 9


def session(t: np.ndarray, p: np.ndarray, start: int, seconds: int = 23400) -> list[dict]:
    """One row per moment, every ten seconds: the volatility before it and the worst move after it, per window."""
    out = []
    grid = start + np.arange(seconds + 1) * S
    idx = np.searchsorted(t, grid, "right") - 1
    if len(t) < 2 or idx[0] >= len(t):
        return out
    each = p[np.maximum(idx, 0)]
    ret = np.diff(np.log(each))
    for k in range(BACK_S, seconds - int(max(WINDOWS)), STEP_S):
        at, i = grid[k], idx[k]
        if i < 0 or at - t[i] > 5 * S:                        # after an early close, or halted: no market to measure
            continue
        row = {"min": k // 60, "vol": float(ret[k - BACK_S:k].std() * 1e4), "stale_s": float((at - t[i]) / S), "down": [], "up": []}
        for w in WINDOWS:
            seg = p[i + 1:np.searchsorted(t, at + int(w * S), "right")]
            row["down"].append(max(0.0, float((p[i] - seg.min()) / p[i] * 1e4)) if len(seg) else 0.0)
            row["up"].append(max(0.0, float((seg.max() - p[i]) / p[i] * 1e4)) if len(seg) else 0.0)
        out.append(row)
    return out


def tell(rows: list[dict]) -> dict:
    out = {"moments": len(rows)}
    for j, w in enumerate(WINDOWS if rows else ()):
        x = np.array([r[side][j] for r in rows for side in ("down", "up")])
        out[f"{w:g}s"] = {**{f"p{q}": round(float(np.percentile(x, q)), 2) for q in (50, 95, 99)}, "max": round(float(x.max()), 2),
                          "beyond_bps_pct": {str(g): round(float((x >= g).mean() * 100), 3) for g in GAPS}}
    return out


def summary(rows: list[dict]) -> dict:
    cut = float(np.percentile([r["vol"] for r in rows], 90))
    return {"volatile_from_bps_a_second": round(cut, 3), "all": tell(rows), "calm": tell([r for r in rows if r["vol"] < cut]), "volatile": tell([r for r in rows if r["vol"] >= cut]),
            "first_half_hour": tell([r for r in rows if r["min"] < 30])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="QQQ")
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if market_busy():
        raise SystemExit("market hours: the paper session keeps its quota")
    c = Client(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""), per_min=150)
    rows, days = {"every_trade": [], "exchange_trades": []}, {}
    for d in trading_days(date.fromisoformat(a.end), a.days):
        o = session_open_ns(d)
        iso = lambda ns: str(np.datetime64(ns, "ns"))[:23] + "Z"  # noqa: E731
        x = trade_arrays(c.pages("trades", a.symbol, iso(o), iso(o + 23400 * S)))
        days[str(d)] = {}
        for name, ok in (("every_trade", x["regular"]), ("exchange_trades", x["regular"] & ~x["d"])):
            got = session(x["t"][ok], x["p"][ok], o)
            days[str(d)][name] = {"trades": int(ok.sum()), "left_out": int((~ok).sum()), "moments": len(got),
                                  "worst_bps": {f"{w:g}s": round(max(max(r["down"][j], r["up"][j]) for r in got), 2) for j, w in enumerate(WINDOWS)} if got else {}}
            rows[name] += got
        print(d, days[str(d)], flush=True)
    out = {"symbol": a.symbol, "windows_s": WINDOWS, "days": days, "sessions": sum(bool(v["every_trade"]["moments"]) for v in days.values()), "summary": {k: summary(v) for k, v in rows.items()}}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out["summary"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
