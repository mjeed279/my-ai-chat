"""How old and how wrong is the price that an exit is decided on? Read-only, QQQ, a few requests a minute.

During the session it asks for IEX's last trade and last quote in turn. When the free plan serves the full tape
(15 minutes later) it lays the market's own quotes over the same moments: what the market was when our
answer came, and how far it stood from what we had read.

    python -m trading.price_age --minutes 10 --out price_age.json
"""

from __future__ import annotations

import argparse
import json
import os
import time as _time
import urllib.parse
from bisect import bisect_right
from datetime import datetime, timedelta, timezone

from .flow import Client

DATA = "https://data.alpaca.markets/v2/stocks"
PAUSE_S = 4.0


def ns(t: str) -> int:
    head, _, frac = t.rstrip("Z").partition(".")
    return int(datetime.fromisoformat(head + "+00:00").timestamp()) * 10 ** 9 + int((frac + "0" * 9)[:9])


def look(c: Client, symbol: str, now=lambda: datetime.now(timezone.utc)) -> dict:
    row = {}
    for kind, key in (("trades", "trade"), ("quotes", "quote")):
        sent = now()
        x = c.get(f"{DATA}/{symbol}/{kind}/latest?feed=iex")[key]
        done = now()
        row[key] = {"sent": sent.isoformat(), "done": done.isoformat(), "took_s": round((done - sent).total_seconds(), 3), "at": x["t"], "age_s": round(done.timestamp() - ns(x["t"]) / 1e9, 3),
                    **({"p": x["p"]} if key == "trade" else {"bid": x["bp"], "ask": x["ap"]})}
    return row


def pct(x: list[float]) -> dict:
    x = sorted(x)
    return {"n": len(x), **({f"p{q}": round(x[min(len(x) - 1, int(q / 100 * len(x)))], 3) for q in (50, 95, 99)} | {"max": round(x[-1], 3)} if x else {})}


def against(rows: list[dict], market: list[dict]) -> dict:
    """Basis points by which the market's bid stood BELOW what we took for the price of a sale: the part that hurts."""
    ok = [q for q in market if q["bp"] > 0 and q["ap"] >= q["bp"]]
    t = [ns(q["t"]) for q in ok]
    out = {"trade": [], "quote_bid": []}
    for r in rows:
        for k, field, name in (("trade", "p", "trade"), ("quote", "bid", "quote_bid")):
            done = int(datetime.fromisoformat(r[k]["done"]).timestamp() * 1e9)
            i = bisect_right(t, done) - 1
            if i < 0 or not r[k][field] or done - t[i] > 5 * 10 ** 9:
                continue
            out[name].append((r[k][field] - ok[i]["bp"]) / ok[i]["bp"] * 1e4)
    return {k: {**pct(v), "worst_other_way": round(min(v), 3) if v else None, "beyond_5_bps_pct": round(100 * sum(x >= 5 for x in v) / len(v), 2) if v else None} for k, v in out.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="QQQ")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    c = Client(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""), per_min=60)
    rows, start = [], datetime.now(timezone.utc)
    while (datetime.now(timezone.utc) - start).total_seconds() < a.minutes * 60:
        rows.append(look(c, a.symbol))
        _time.sleep(PAUSE_S)
    end = datetime.now(timezone.utc)
    out = {"symbol": a.symbol, "from": start.isoformat(), "to": end.isoformat(), "age_s": {k: pct([r[k]["age_s"] for r in rows]) for k in ("trade", "quote")},
           "took_s": pct([r[k]["took_s"] for r in rows for k in ("trade", "quote")]), "rows": rows}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f)
    _time.sleep(max(0.0, (end + timedelta(minutes=16) - datetime.now(timezone.utc)).total_seconds()))
    iso = lambda t: urllib.parse.quote(t.strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")  # noqa: E731
    market = c.pages("quotes", a.symbol, urllib.parse.unquote(iso(start - timedelta(seconds=10))), urllib.parse.unquote(iso(end)))
    out["market_quotes"], out["read_above_market_bid_bps"] = len(market), against(rows, market)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
