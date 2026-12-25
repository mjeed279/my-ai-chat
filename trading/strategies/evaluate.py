"""Judge a fixed-parameter strategy on real data, without any parameter search.

A strategy whose rules were all fixed before testing needs no walk-forward
selection: every session after the warm-up is out of sample. The verdict uses the
same rule and the same trial ledger deflation as trading/research.py, and the
report splits results by year so one lucky stretch cannot carry the verdict. It is one run of one
account, so a drawdown halt lasts to the end (``halted``). As there, a verdict is positive only with the
harsher runs of ``bounds`` and data files of known origin.

    python -m trading.strategies.evaluate --csv-dir data/cache --symbols SPY,QQQ,IWM --costs dynamic
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict

from ..backtest import PARTICIPATION, Backtester, bounds
from ..costs import DYNAMIC, NBBO, CostModel
from ..data import doubts, load_csv, provenance, synthetic
from ..hours import regular
from ..metrics import summarize
from ..research import by_day, trials_total, verdict
from ..risk import RiskLimits
from .noise import NoiseBoundaryMomentum

FIXED_STRATEGIES = {"noise_momentum": NoiseBoundaryMomentum}
ZERO = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)      # and no borrow, see ``evaluate``
KEYS = ("trades", "days", "total_return", "sharpe", "sharpe_p05", "sharpe_p95", "mean_daily_bps_p05", "mean_daily_bps_p95", "psr", "dsr", "n_trials", "max_drawdown",
        "profit_factor", "win_rate", "avg_r", "borrow", "partial_fills", "unreal_fills", "assumed")


def evaluate(bars, strategy="noise_momentum", allow_short=False, costs=None, from_day=120,
             warmup=20, n_trials=1, equity=100_000.0, doubt=()) -> dict:
    """Feed ``warmup`` sessions before ``from_day`` for the strategy's history, and allow
    entries only from session ``from_day`` (120 matches the first out-of-sample day of
    research.py's default walk-forward, so results are comparable with ORB's)."""
    days = by_day(bars)
    if len(days) <= from_day:
        return {"verdict": "insufficient_evidence", "reason": f"{len(days)} sessions <= from_day {from_day}"}
    start = days[from_day][0].ts.date()
    feed = [b for d in days[max(0, from_day - warmup):] for b in d]
    costs = costs or CostModel()

    def go(model, share):
        strat = FIXED_STRATEGIES[strategy](allow_short=allow_short, trade_from=start)
        return Backtester(strat, RiskLimits(allow_short=allow_short), model, equity, max_participation=share, **({"borrow_rate": 0.0} if costs == ZERO else {})).run(feed)
    res = go(costs, PARTICIPATION)
    s = summarize(res, n_trials)
    harsh = bounds(lambda model, share: summarize(go(model, share)), costs)
    years = defaultdict(list)
    for t in res.trades:
        years[t.exit_ts.year].append(t)
    by_year = {y: {"trades": len(ts), "avg_r": round(sum(t.r_multiple for t in ts) / len(ts), 4),
                   "net_pnl": round(sum(t.net_pnl for t in ts), 2)} for y, ts in sorted(years.items())}
    exits = defaultdict(int)
    for t in res.trades:
        exits[t.exit_reason] += 1
    return {"strategy": strategy, "allow_short": allow_short, "from": str(start),
            "summary": {k: s.get(k) for k in KEYS}, "by_year": by_year, "exits": dict(exits), "halted": res.halted,
            "rejections": dict(res.rejections), "bounds": harsh, "doubts": list(doubt),
            "verdict": verdict(s, costs in (DYNAMIC, NBBO), harsh, doubt)}


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv-dir")
    src.add_argument("--synthetic", type=int, metavar="DAYS")
    ap.add_argument("--symbols", default="SPY")
    ap.add_argument("--strategy", choices=sorted(FIXED_STRATEGIES), default="noise_momentum")
    ap.add_argument("--allow-short", action="store_true")
    ap.add_argument("--costs", choices=["fixed", "dynamic", "nbbo", "zero"], default="dynamic",
                    help="zero is a diagnostic of the gross edge and never yields a candidate")
    ap.add_argument("--from-day", type=int, default=120)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    n_trials = trials_total() if a.csv_dir else 1
    costs = {"dynamic": DYNAMIC, "fixed": CostModel(), "nbbo": NBBO, "zero": ZERO}[a.costs]
    report = {}
    for i, sym in enumerate(a.symbols.split(",")):
        path = os.path.join(a.csv_dir or "", f"{sym}.csv")
        bars = regular(load_csv(path, sym)) if a.csv_dir else synthetic(a.synthetic, symbol=sym, seed=i)
        origin = provenance(path) if a.csv_dir else {"origin": "synthetic"}
        report[sym] = {"costs": a.costs, "data": origin, **evaluate(bars, a.strategy, a.allow_short, costs, a.from_day,
                                                                     n_trials=n_trials, doubt=doubts(origin) if a.csv_dir else ())}
        if a.costs == "zero" and report[sym]["verdict"] in ("candidate_for_paper_trading", "fixed_costs_only"):
            report[sym]["verdict"] = "gross_edge_only"
    text = json.dumps(report, indent=1, default=str)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    print(text)
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a", encoding="utf-8") as f:
            f.write(f"### {a.strategy} short={a.allow_short} costs={a.costs}\n\n")
            f.write("| symbol | verdict | trades | return | sharpe | dsr | PF | avg R |\n|---|---|---|---|---|---|---|---|\n")
            for sym, r in report.items():
                s = r.get("summary") or {}
                f.write(f"| {sym} | {r['verdict']} | {s.get('trades')} | {s.get('total_return')} | "
                        f"{s.get('sharpe')} | {s.get('dsr')} | {s.get('profit_factor')} | {s.get('avg_r')} |\n")
    return report


if __name__ == "__main__":
    main()
