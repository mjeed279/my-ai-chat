"""Runner for batch 2's simulation studies (no new trading rule is judged here).

Version note: the published leverage table was made by `git show 1673ed8:trading/leverage40.py`,
without the thin-book scenario and the count of accounts below zero. It was not made again.

    python -m trading.batch2 leverage --csv QQQ.csv --out leverage40.json
"""

from __future__ import annotations

import argparse
import json
import os

from . import confirm as C
from . import leverage40 as V
from . import opportunity as O
from . import sizing as S
from .batch1b import config
from .data import load_csv, provenance


def leverage(csv: str) -> dict:
    """The proven base trades of 2016-2023 at every level from 0.25x to 40x."""
    _, cfg, cal = config("phase1")
    _, good, _ = C.sessions(load_csv(csv, "QQQ"), cal, cfg["data"])
    rows, _, eq = O.base_run(good, cfg)
    paths = V.from_book(S.Book(rows, good, sorted(eq), cfg))
    net = sum(r.trade.net_pnl for r in rows) / sum(r.trade.qty * r.trade.entry_price for r in rows)
    out = V.study(paths, net)
    out["volatility"] = V.volatility_forecasts(good)
    return {"study": "leverage to 40x", "data": provenance(csv), "trades": len(rows), "sessions": len(paths), "net_bps": round(net * 1e4, 3), "data_sha256": C.sha256(csv), **out}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("study", choices=["leverage"])
    ap.add_argument("--csv", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    r = leverage(a.csv)
    r.update(commit=os.environ.get("GITHUB_SHA"), run=os.environ.get("GITHUB_RUN_ID"))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(r, f, separators=(",", ":"))
    print(V.report(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
