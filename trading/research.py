"""Walk-forward research: pick parameters in-sample, judge them only out-of-sample.

Each fold trains on ``train_days`` sessions, then tests the chosen parameters on the
next ``test_days`` sessions, rolling forward. The verdict uses only the stitched
out-of-sample trades, and it reports how many configurations were tried so
selection bias is visible.

The out-of-sample folds are one run of one account: equity, its peak and the drawdown halt go on
from fold to fold ("until a human resets it"), as they would live. Each fold's strategy sees the
``warmup`` sessions before its test without trading. A fold in which no configuration made
``MIN_TRADES`` trades in training takes none and stays out. No position survives a session, so
training and test days never share a trade.

Version note: the opening-range studies in trials.json (runs 50823428272 and 50860772487, 2026-12-21)
were made by `git show f6eefef:trading/research.py` or earlier: a new account and a cold strategy in
every fold, and a choice even where nothing had traded enough. They are not results of this code.

    python -m trading.research --csv-dir data/cache --symbols SPY,QQQ --out report.json
    python -m trading.research --synthetic 260 --out report.json
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
from collections import defaultdict
from statistics import mean

from .backtest import Backtester, Result
from .costs import DYNAMIC, CostModel
from .data import load_csv, synthetic
from .hours import regular
from .metrics import summarize
from .risk import RiskLimits
from .strategy import OpeningRangeBreakout, Strategy

MIN_TRADES = 10                  # fewer in training: nothing to choose by
GRID = {"minutes": [5, 15, 30], "r_target": [1.0, 1.5, 2.0, 3.0]}
TRIALS = os.path.join(os.path.dirname(__file__), "trials.json")


def trials_total(path: str = TRIALS) -> int:
    """Every strategy variant ever judged on real data counts as a trial. The verdict is
    deflated by the total, so trying many ideas on the same history cannot manufacture
    a candidate. Append an entry to trials.json before evaluating a new strategy."""
    with open(path, encoding="utf-8") as f:
        entries = json.load(f)["trials"]
    return max(1, sum(int(e["configs"]) * len(e["symbols"]) for e in entries))


def by_day(bars):
    days = defaultdict(list)
    for b in bars:
        days[b.ts.date()].append(b)
    return [days[d] for d in sorted(days)]


def configs(grid=GRID):
    keys = sorted(grid)
    for vals in itertools.product(*(grid[k] for k in keys)):
        yield dict(zip(keys, vals))


def score(s: dict) -> float:
    # rank by average R per trade with a floor on activity; ties broken by Sharpe
    if s["trades"] < MIN_TRADES or s["avg_r"] is None:
        return float("-inf")
    return s["avg_r"] + 1e-3 * (s["sharpe"] or 0)


class Folds(Strategy):
    """The chosen strategies one after the other in a single run. ``plan``: (first warm-up day,
    first test day, last test day, strategy). Each sees its days; only the one under test speaks."""
    name = "folds"

    def __init__(self, plan):
        self.plan, self.active, self.live = plan, None, []

    @property
    def max_signal_age(self):
        return getattr(self.active, "max_signal_age", None)

    def on_day(self, day) -> None:
        self.live = [s for a, _, z, s in self.plan if a <= day <= z]
        self.active = next((s for _, b, z, s in self.plan if b <= day <= z), None)
        for s in self.live:
            if hasattr(s, "on_day"):
                s.on_day(day)

    def on_fill(self, signal, qty) -> None:          # for engines that report fills
        if hasattr(self.active, "on_fill"):
            self.active.on_fill(signal, qty)

    def on_bar(self, bar, position):
        out = []
        for s in self.live:
            said = s.on_bar(bar, position if s is self.active else None)
            if s is self.active:
                out = said or []
        return out


def walk_forward(bars, train_days=120, test_days=20, limits=None, costs=None, grid=GRID,
                 equity=100_000.0, n_trials: int | None = None,
                 strategy_factory=OpeningRangeBreakout, warmup: int = 20) -> dict:
    """Run a fresh strategy instance for every train candidate and OOS fold.

    The strategy factory receives the selected configuration as keyword arguments.
    Reusing an instance is rejected: state from the training phase (or a prior fold)
    must never leak into an out-of-sample run.
    """
    limits, costs = limits or RiskLimits(), costs or CostModel()
    days = by_day(bars)
    folds, plan = [], []
    instances = []

    def fresh_strategy(cfg):
        strategy = strategy_factory(**dict(cfg))
        if any(strategy is prior for prior in instances):
            raise ValueError("strategy_factory must return a fresh instance for every backtest")
        instances.append(strategy)
        return strategy

    for start in range(0, len(days) - train_days - test_days + 1, test_days):
        first = start + train_days
        train = [b for d in days[start:first] for b in d]
        ranked = []
        for cfg in configs(grid):
            s = summarize(Backtester(fresh_strategy(cfg), limits, costs, equity).run(train))
            ranked.append((score(s), cfg, s))
        ranked.sort(key=lambda x: x[0], reverse=True)
        best_score, best, ins = ranked[0]
        chosen = best_score > float("-inf")
        a, z = days[first][0].ts.date(), days[first + test_days - 1][0].ts.date()
        if chosen:
            plan.append((days[max(0, first - warmup)][0].ts.date(), a, z, fresh_strategy(best)))
        folds.append({"test_from": str(a), "test_to": str(z), "params": best if chosen else None,
                      "in_sample_avg_r": ins["avg_r"] if chosen else None})
    oos = Result(equity)
    if folds:
        first = days[train_days][0].ts.date()
        oos = Backtester(Folds(plan), limits, costs, equity).run(
            [b for d in days[max(0, train_days - warmup):train_days + len(folds) * test_days] for b in d])
        oos.equity_curve = [(ts, eq) for ts, eq in oos.equity_curve if ts.date() >= first]      # the first warm-up is not a result
    eq = equity
    for f in folds:
        mine = Result(eq, [(ts, v) for ts, v in oos.equity_curve if f["test_from"] <= str(ts.date()) <= f["test_to"]],
                      [t for t in oos.trades if f["test_from"] <= str(t.entry_ts.date()) <= f["test_to"]])
        st = summarize(mine)
        eq = mine.equity_curve[-1][1]
        f.update(oos_avg_r=st["avg_r"], oos_trades=st["trades"], oos_return=st["total_return"])
    n_trials = n_trials or len(list(configs(grid)))
    traded = [f for f in folds if f["in_sample_avg_r"] is not None]      # no choice: nothing to compare
    summary = summarize(oos, n_trials) if folds else None
    return {
        "configs_tried_per_fold": len(list(configs(grid))),
        "n_trials": n_trials,
        "folds": folds,
        "folds_without_choice": sum(f["params"] is None for f in folds),
        "halted": oos.halted,
        "out_of_sample": summary,
        "in_sample_minus_oos_avg_r": (mean(f["in_sample_avg_r"] - (f["oos_avg_r"] or 0) for f in traded)
                                      if traded else None),
        # Fixed costs remain a comparison only; promotion requires the calibrated
        # dynamic model used by the paper-research workflow.
        "verdict": verdict(summary, costs == DYNAMIC),
    }


def verdict(s, dynamic_costs: bool = True) -> str:
    if not s or s["trades"] < 100:
        return "insufficient_evidence"
    if (s["dsr"] or 0) >= 0.95 and (s["avg_r"] or 0) > 0 and (s["profit_factor"] or 0) > 1.1:
        return "candidate_for_paper_trading" if dynamic_costs else "fixed_costs_only"
    return "no_edge_after_costs"


def effective_trials(requested: int | None, ledger_minimum: int | None) -> int | None:
    """A real-data run may increase, but never understate, the trial ledger."""
    if ledger_minimum is None:
        return requested
    return max(ledger_minimum, requested or 0)


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv-dir")
    src.add_argument("--synthetic", type=int, metavar="DAYS")
    ap.add_argument("--symbols", default="SPY")
    ap.add_argument("--train-days", type=int, default=120)
    ap.add_argument("--test-days", type=int, default=20)
    ap.add_argument("--allow-short", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--trials", type=int, help="override the trial count from trading/trials.json")
    ap.add_argument("--costs", choices=["fixed", "dynamic"], default="dynamic",
                    help="dynamic is never cheaper than fixed (see trading/costs.py)")
    a = ap.parse_args(argv)
    n_trials = effective_trials(a.trials, trials_total() if a.csv_dir else None)
    report = {}
    for sym in a.symbols.split(","):
        bars = (regular(load_csv(os.path.join(a.csv_dir, f"{sym}.csv"), sym)) if a.csv_dir
                else synthetic(a.synthetic, symbol=sym))
        report[sym] = walk_forward(bars, a.train_days, a.test_days, RiskLimits(allow_short=a.allow_short),
                                   costs=DYNAMIC if a.costs == "dynamic" else CostModel(), n_trials=n_trials)
        report[sym]["costs"] = a.costs
    text = json.dumps(report, indent=2, default=str)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        print(json.dumps(compact(report), indent=1, default=str))
        md = os.environ.get("GITHUB_STEP_SUMMARY")
        if md:
            with open(md, "a") as f:
                f.write(markdown(report))
    else:
        print(text)
    return report


KEYS = ["trades", "days", "total_return", "sharpe", "psr", "dsr", "n_trials", "max_drawdown", "profit_factor",
        "win_rate", "avg_r", "fees"]


def compact(report: dict) -> dict:
    out = {}
    for sym, r in report.items():
        s = r["out_of_sample"] or {}
        out[sym] = {"verdict": r["verdict"], "costs": r.get("costs"), "folds": len(r["folds"]),
                    "folds_without_choice": r["folds_without_choice"], "halted": r["halted"],
                    "configs_per_fold": r["configs_tried_per_fold"],
                    "in_sample_minus_oos_avg_r": _r(r["in_sample_minus_oos_avg_r"]),
                    **{k: _r(s.get(k)) for k in KEYS},
                    "exit_reasons": s.get("exit_reasons"), "params": [f["params"] for f in r["folds"]]}
    return out


def markdown(report: dict) -> str:
    rows = ["| symbol | verdict | " + " | ".join(KEYS) + " |", "|" + "---|" * (len(KEYS) + 2)]
    for sym, c in compact(report).items():
        rows.append(f"| {sym} | {c['verdict']} | " + " | ".join(str(c[k]) for k in KEYS) + " |")
    return "## Walk-forward (out-of-sample only)\n\n" + "\n".join(rows) + "\n"


def _r(x):
    return round(x, 4) if isinstance(x, float) else x


if __name__ == "__main__":
    main()
