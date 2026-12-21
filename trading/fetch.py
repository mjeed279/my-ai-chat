"""python -m trading.fetch --symbols SPY,QQQ --start 2025-01-01 --end 2026-12-01 --out data/cache

Reads ALPACA_PAPER_KEY_ID and ALPACA_PAPER_SECRET from the environment.
"""

from __future__ import annotations

import argparse
import os
import sys

from .alpaca_data import fetch_bars, to_session_rows, write_csv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", default="data/cache")
    ap.add_argument("--feed", choices=["iex", "sip"], default="iex",
                    help="sip = consolidated tape; the free plan serves SIP history older than 15 minutes")
    a = ap.parse_args(argv)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    if not key or not secret:
        print("ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET not set; nothing fetched.", file=sys.stderr)
        return 2
    syms = a.symbols.split(",")
    data = fetch_bars(syms, a.start + "T00:00:00Z", a.end + "T23:59:59Z", key, secret, feed=a.feed)
    for s in syms:
        n = write_csv(os.path.join(a.out, f"{s}.csv"), s, to_session_rows(data.get(s, [])))
        print(f"{s}: {n} bars ({a.feed})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
