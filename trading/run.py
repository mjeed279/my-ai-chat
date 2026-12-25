"""Command line: run a backtest and print a JSON summary.

    python -m trading.run --synthetic 60 --strategy orb
    python -m trading.run --csv bars.csv --symbol SPY --strategy orb
"""

from __future__ import annotations

import argparse
import json

from .backtest import Backtester
from .costs import CostModel
from .data import load_csv, synthetic
from .hours import regular
from .metrics import summarize
from .risk import RiskLimits
from .strategy import STRATEGIES


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--csv")
    src.add_argument("--synthetic", type=int, metavar="DAYS")
    ap.add_argument("--symbol")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--strategy", choices=sorted(STRATEGIES), default="orb")
    ap.add_argument("--equity", type=float, default=100_000.0)
    ap.add_argument("--allow-short", action="store_true")
    a = ap.parse_args(argv)
    bars = regular(load_csv(a.csv, a.symbol)) if a.csv else synthetic(a.synthetic, seed=a.seed)
    strat = STRATEGIES[a.strategy](allow_short=a.allow_short) if a.strategy == "orb" else STRATEGIES[a.strategy](seed=a.seed)
    res = Backtester(strat, RiskLimits(allow_short=a.allow_short or a.strategy == "random"),
                     CostModel(), a.equity).run(bars)
    out = summarize(res)
    print(json.dumps(out, indent=2, default=str))
    return out


if __name__ == "__main__":
    main()
