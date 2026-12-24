"""Leverage by simulation only: what borrowing would do to a strategy's daily results.

Research tool; nothing here changes the paper runner, whose limits stay as they are, and
nothing is ever sent to a broker. Input: daily profit in dollars for a strategy (for example
``daily_pnl_usd`` from trading/regime.py) at one position of ``notional`` per symbol, and the
day's lowest point (``daily_low_usd``), open positions included. Drawdown and ruin are read at
that low. Without it only closes are known and every risk number is too small: the result then
says ``"intraday": False``.

- 1x = equity equal to the capital the positions use (notional x symbols).
- Leverage L multiplies the daily return. Intraday strategies are flat overnight, so no
  margin interest is charged; ``overnight_rate`` applies only if ``overnight`` is set.
- US day-trading buying power is 4x equity intraday (2x overnight); no level above 4 is run.
- Block bootstrap of trading days (5-day blocks, 4,000 one-year paths): median and 5th
  percentile annual return, median and 95th percentile maximum drawdown, probability of a
  20% / 50% drawdown and of ending the year down. The growth-optimal (Kelly) leverage is
  mean / variance of the daily return, shown for reference only: it assumes the past mean
  is the true one.
- Not simulated here: the broker's forced sale (trading/leverage40.py does, minute by minute).

Version note: the stored table (trials.json, run 50985188653, 2026-12-22) came from daily closes
only, by `git show 4d10949:trading/leverage.py`. It is not a result of this code.

    python -m trading.leverage --input regime.json --path 30.select_t1 --symbols 3
"""

from __future__ import annotations

import argparse
import json

import numpy as np

LEVELS = (1.0, 2.0, 3.0, 4.0)
YEAR = 252


def simulate(daily_ret: np.ndarray, levels=LEVELS, paths: int = 4000, block: int = 5, seed: int = 0,
             overnight: bool = False, overnight_rate: float = 0.07, daily_low: np.ndarray | None = None) -> dict:
    r = np.asarray(daily_ret, float)
    low = np.minimum(r, 0.0) if daily_low is None else np.asarray(daily_low, float)
    if not len(r) or not np.isfinite(r).all():
        raise ValueError("daily returns are empty or have missing values")
    if low.shape != r.shape or not (low <= np.minimum(r, 0.0) + 1e-12).all():
        raise ValueError("daily_low must hold, for each day, a point at or below its close and its start")
    rng = np.random.default_rng(seed)
    n_blocks = -(-YEAR // block)
    starts = rng.integers(0, max(1, len(r) - block + 1), size=(paths, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)).reshape(paths, -1)[:, :YEAR]
    base, dip = (v[np.clip(idx, 0, len(r) - 1)] for v in (r, low))
    out = {"days": int(len(r)), "intraday": daily_low is not None, "mean_daily_1x": float(r.mean()), "sd_daily_1x": float(r.std()),
           "kelly_leverage": round(float(r.mean() / r.var()), 2) if r.std() > 1e-9 and r.mean() > 0 else 0.0}
    for L in levels:
        owed = overnight * (L - 1) * overnight_rate / YEAR
        gone = np.maximum.accumulate(L * dip - owed <= -1.0, axis=1)     # the account is empty at the low: no recovery by the close
        eq = np.where(gone, 0.0, np.cumprod(1 + np.maximum(L * base - owed, -1.0), axis=1))
        ruined = (eq <= 0.0).any(axis=1)
        before = np.column_stack([np.ones(len(eq)), eq[:, :-1]])
        peak = np.maximum.accumulate(before, axis=1)               # the account starts at 1: a loss from day one counts
        dd = 1 - (np.maximum(before * (1 + L * dip - owed), 0.0) / peak).min(axis=1)
        final = eq[:, -1] - 1
        out[f"{L:g}x"] = {"annual_median": round(float(np.median(final)), 4),
                          "annual_p05": round(float(np.quantile(final, 0.05)), 4),
                          "annual_p95": round(float(np.quantile(final, 0.95)), 4),
                          "maxdd_median": round(float(np.median(dd)), 4),
                          "maxdd_p95": round(float(np.quantile(dd, 0.95)), 4),
                          "p_dd_20": round(float((dd >= 0.2).mean()), 4),
                          "p_dd_50": round(float((dd >= 0.5).mean()), 4),
                          "p_down_year": round(float((final < 0).mean()), 4),
                          "p_ruin": round(float(ruined.mean()), 4)}
    return out


def from_pnl(pnl_usd: dict, notional: float, symbols: int) -> np.ndarray:
    return np.array([pnl_usd[k] for k in sorted(pnl_usd)], float) / (notional * symbols)      # also for the lows


def report(name: str, res: dict) -> str:
    lines = [f"{name}: {res['days']} days, mean {res['mean_daily_1x'] * 1e4:+.2f} bps/day at 1x, "
             f"sd {res['sd_daily_1x'] * 1e4:.1f} bps, Kelly leverage {res['kelly_leverage']}"
             + ("" if res["intraday"] else " (daily closes only: risk is understated)"),
             f"{'lev':>4} {'median yr':>10} {'p5 yr':>8} {'p95 yr':>8} {'med DD':>7} {'p95 DD':>7} "
             f"{'P(DD20)':>8} {'P(DD50)':>8} {'P(down)':>8}"]
    for k, v in res.items():
        if k.endswith("x") and isinstance(v, dict):
            lines.append(f"{k:>4} {v['annual_median']:>10.2%} {v['annual_p05']:>8.2%} {v['annual_p95']:>8.2%} "
                         f"{v['maxdd_median']:>7.2%} {v['maxdd_p95']:>7.2%} {v['p_dd_20']:>8.2%} {v['p_dd_50']:>8.2%} "
                         f"{v['p_down_year']:>8.2%}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="JSON with daily_pnl_usd per config (trading/regime.py)")
    ap.add_argument("--paths", default="15.select_t1,30.select_t1,30.momentum",
                    help="comma list of <horizon>.<config>")
    ap.add_argument("--notional", type=float, default=5000.0)
    ap.add_argument("--symbols", type=int, default=3)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    src = json.load(open(a.input, encoding="utf-8"))
    res = {}
    for p in a.paths.split(","):
        h, name = p.split(".", 1)
        low = src[h].get("daily_low_usd", {}).get(name)
        res[p] = simulate(from_pnl(src[h]["daily_pnl_usd"][name], a.notional, a.symbols),
                          daily_low=None if low is None else np.minimum(from_pnl(low, a.notional, a.symbols), 0.0))
        print(report(p, res[p]), "\n", flush=True)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
