"""python -m trading.fetch --symbols SPY,QQQ --start 2025-01-01 --end 2026-12-01 --out data/cache

Reads ALPACA_PAPER_KEY_ID and ALPACA_PAPER_SECRET from the environment.

Nothing is saved (exit code 1) when a symbol lacks a whole session of NYSE's calendar, when a SIP
session holds under half of its minutes, or when a bar is impossible, doubled or out of order.
Smaller gaps are printed and written to the record next to the file: the feeds have real ones (on
2016-02-22 the consolidated tape has 340 of 390 minutes of QQQ), and on IEX a minute without a
trade has no bar. ``--allow-gaps`` saves anyway, with the gaps on record (a stock listed later).

``--known-gaps 2025-03-10`` names the sessions that the source is known not to have (IEX has no bar of
SPY, QQQ or IWM on that day). Exactly these may be missing: any other missing session is still an error, and
so is a named one that has bars or lies outside the period, because then the list is wrong. They go on record.

The file name carries no feed, so a file of the other feed, or of unknown origin, is not
overwritten without ``--replace``.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone

from .alpaca_data import NY, fetch_bars, to_session_rows, write_csv
from .atomic import write_json
from .data import DataError, fingerprint, gaps, record, validate
from .models import Bar


def days(text: str) -> list[str]:
    """A comma list of days, each once, as the record writes them."""
    return sorted({date.fromisoformat(d.strip()).isoformat() for d in text.split(",")})


def check(symbol: str, rows: list[dict], start: str, end: str, feed: str, known=()) -> tuple[dict, list[str]]:
    """(gaps, reasons not to save) of the rows of one symbol. ``known``: the sessions that have to be missing."""
    try:
        bars = validate([Bar(symbol, datetime.fromisoformat(r["timestamp"]), *(float(r[k]) for k in ("open", "high", "low", "close", "volume")))
                         for r in rows])
    except DataError as e:
        return {}, [str(e)]
    last = min(date.fromisoformat(end), datetime.now(NY).date() - timedelta(days=1))       # today is not over
    g = gaps(bars, date.fromisoformat(start), last)
    lost, there = [d for d in g["missing"] if d not in known], [d for d in known if d not in g["missing"]]
    why = [f"{len(lost)} of {g['sessions']} sessions missing: {', '.join(lost[:5])}"] if lost else []
    why += [f"named as known gaps, but not missing sessions of this period: {', '.join(there)}"] if there else []
    if feed == "sip":
        half = [f"{d} ({t})" for d, t in g["short"].items() if int(t.split()[0]) < 0.5 * int(t.split()[2])]
        why += [f"{len(half)} sessions with under half of their minutes: {', '.join(half[:5])}"] if half else []
    return g, why


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", default="data/cache")
    ap.add_argument("--feed", choices=["iex", "sip"], default="iex",
                    help="sip = consolidated tape; the free plan serves SIP history older than 15 minutes")
    some = ap.add_mutually_exclusive_group()
    some.add_argument("--allow-gaps", action="store_true", help="save although sessions are missing (they stay on record)")
    some.add_argument("--known-gaps", type=days, default=[], metavar="DAY[,DAY]", help="exactly these sessions are missing at the source")
    ap.add_argument("--replace", action="store_true", help="overwrite a file of the other feed or of unknown origin")
    a = ap.parse_args(argv)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    if not key or not secret:
        print("ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET not set; nothing fetched.", file=sys.stderr)
        return 2
    syms = a.symbols.split(",")
    for s in syms:
        path = os.path.join(a.out, f"{s}.csv")
        had = (record(path) or {}).get("feed", "unknown") if os.path.exists(path) else a.feed
        if had != a.feed and not a.replace:
            print(f"::error::{path} holds {had} data: use another --out, or --replace. Nothing fetched.", file=sys.stderr)
            return 1
    data = fetch_bars(syms, a.start + "T00:00:00Z", a.end + "T23:59:59Z", key, secret, feed=a.feed)
    rows = {s: to_session_rows(data.get(s, [])) for s in syms}
    found = {s: check(s, rows[s], a.start, a.end, a.feed, a.known_gaps) for s in syms}
    bad = {s: why for s, (g, why) in found.items() if why and not (a.allow_gaps and g)}   # broken bars are never saved
    if bad:
        for s, why in bad.items():
            print(f"::error::{s} ({a.feed}): {'; '.join(why)}", file=sys.stderr)
        print("Nothing saved.", file=sys.stderr)
        return 1
    for s in syms:
        path, g = os.path.join(a.out, f"{s}.csv"), found[s][0]
        n = write_csv(path, s, rows[s])
        write_json(path + ".meta.json", {"symbol": s, "feed": a.feed, "source": "Alpaca v2 stock bars", "timeframe": "1Min", "adjustment": "all",
                                         "start": a.start, "end": a.end, "bars": n, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         "sha256": fingerprint(path), "gaps": g, "known_gaps": a.known_gaps}, indent=1)
        print(f"{s}: {n} bars ({a.feed}); {g['sessions']} sessions, {len(g['missing'])} missing, {g['missing_minutes']} minutes without a bar")
        for d, t in g["short"].items():
            print(f"::warning::{s} {d}: {t}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
