"""Two measurements the stocks-in-play registration needs before its lock. Neither computes a profit.

    coverage   Which tickers that traded are missing from our universe? Every session of the judged
               years against FINRA's consolidated daily file, which does not come from our price
               source. Only volumes and names are read.
    quote-age  How many orders would find a quote no older than 5, 30 or 60 s? On random sessions
               of the TRAINING years. It keeps shares and waiting times, no price and no exit.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from collections import Counter, defaultdict

import numpy as np

from . import inplay as I
from . import inplay_run as R
from . import scanner_data as SD
from .flow import Client, market_busy

FILE = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{}.txt"
LEAST, ALL_DAYS, WORST_DAY = 250_000, .99, .97
AGES = (5.0, 30.0, 60.0)


def finra(day: str, get=None) -> dict[str, float]:
    """{ticker: volume reported off exchange that day}."""
    text = (get or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read().decode()))(FILE.format(day.replace("-", "")))
    rows = [x.split("|") for x in text.splitlines()]
    if not rows or rows[0][:5] != ["Date", "Symbol", "ShortVolume", "ShortExemptVolume", "TotalVolume"]:
        raise I.MissingData(f"{day}: not the file it should be")
    out = {r[1]: float(r[4]) for r in rows[1:] if len(r) >= 5 and r[0] == day.replace("-", "")}
    if len(out) < 5000:
        raise I.MissingData(f"{day}: only {len(out)} tickers")
    return out


def cover(day: str, reported: dict[str, float], traded: set[str], names: dict[str, str]) -> dict:
    """``traded``: our candidate tickers with a daily bar that day. A ticker without a name on file
    is counted as missing, not as a fund."""
    big = {s for s, v in reported.items() if v >= LEAST}
    plain = {s for s in big if SD.SYMBOL.match(s)}
    funds = {s for s in plain if s not in traded and SD.FUND.search(names.get(s, "") or "")}
    want = plain - funds
    return {"day": day, "wanted": len(want), "covered": len(want & traded), "missing": sorted(want - traded), "funds": len(funds), "other_classes": sorted(big - plain)}


def coverage(client: Client, broker_get, first: str, last: str, log=print, busy=market_busy, get=None) -> dict:
    days = [c["date"] for c in broker_get(f"/v2/calendar?start={first}&end={last}")]
    assets = broker_get("/v2/assets?asset_class=us_equity")
    names = {a["symbol"]: a["name"] or "" for a in assets}
    who = SD.Identity(SD.actions(client, SD.GONE, first, last), {})
    ours, _ = SD.candidates(assets, who.departed)
    ours, out = sorted(ours), []
    for y in sorted({d[:4] for d in days}):
        have = defaultdict(set)
        for i in range(0, len(ours), 200):
            if busy():
                raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
            for s, rows in SD.bars(client, ours[i:i + 200], max(first, f"{y}-01-01"), min(last, f"{y}-12-31"), "1Day", "sip").items():
                for r in rows:
                    have[r["t"][:10]].add(s)
        for d in (d for d in days if d[:4] == y):
            try:
                out.append(cover(d, finra(d, get), have[d], names))
            except (OSError, I.MissingData) as e:
                out.append({"day": d, "error": f"{type(e).__name__}: {e}"[:160]})
        log(f"{y}: {client.requests} requests", flush=True)
    good = [x for x in out if "error" not in x]
    miss = Counter(s for x in good for s in x["missing"])
    share = sum(x["covered"] for x in good) / max(1, sum(x["wanted"] for x in good))
    worst = min(good, key=lambda x: x["covered"] / max(1, x["wanted"]), default=None)
    low = worst["covered"] / max(1, worst["wanted"]) if worst else 0.0
    return {"what": "coverage", "first": first, "last": last, "sessions": len(days), "unread": [x for x in out if "error" in x], "ticker_days": share, "worst_day": worst and [worst["day"], low],
            "passes": len(good) == len(days) and share >= ALL_DAYS and low >= WORST_DAY, "missing": [[s, n, names.get(s)] for s, n in miss.most_common()],
            "other_classes": Counter(s for x in good for s in x["other_classes"]).most_common(), "days": [{k: x[k] for k in ("day", "wanted", "covered", "funds")} for x in good]}


def ages(o: I.Order, k: I.Tape, close: float) -> dict | None:
    """Shares bought under each limit on the quote's age, and the wait. None: never triggered."""
    cancel, halts = close - 1800, I.infer_halts(k.t, end=close)
    hit = I.first_trade(k, o.sent, cancel, lambda p: p >= o.trigger, halts)
    if hit is None:
        return None
    out = {"ordered": o.qty}
    j = int(np.searchsorted(k.qt, hit + I.REACT, "right")) - 1
    out["age_at_arrival"] = round(float(hit + I.REACT - k.qt[j]), 3) if j >= 0 else None
    for a in AGES:
        f = I.take(1, hit + I.REACT, cancel, o.qty, k, halts, o.limit, max_age=a)
        out[f"{a:.0f}"] = {"shares": sum(n for _, n, *_ in f), "wait_s": round(f[0][0] - hit, 3) if f else None}
    return out


def quote_age(client: Client, broker_get, sessions: int, log=print, busy=market_busy) -> dict:
    first, last = R.TRAIN["B"]
    days = [c["date"] for c in broker_get(f"/v2/calendar?start={first}&end={last}")]
    pick, rows, never = sorted(np.random.default_rng(20261224).choice(days, sessions, replace=False).tolist()), [], 0
    for d in pick:
        if busy():
            raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
        src = R.Source(client, broker_get, d, d, log=lambda *a, **k: None)
        os_, _, _ = R.orders(src, d, "B", None, R.EQUITY)
        got = src.fan(os_, lambda o: ages(o, src.tape(d, o.symbol, 0, src.close[d]), src.close[d]))
        rows += [{"day": d, **g} for g in got if g]
        never += sum(g is None for g in got)
        log(f"{d}: {len(os_)} orders, {client.requests} requests", flush=True)
    return {"what": "quote-age", "days": pick, "never_triggered": never, "triggered": len(rows), "rows": rows,
            "by_limit": {f"{a:.0f}": {"accepted": float(np.mean([r[f"{a:.0f}"]["shares"] > 0 for r in rows])), "complete": float(np.mean([r[f"{a:.0f}"]["shares"] == r["ordered"] for r in rows])),
                                      "share_of_ordered": float(np.mean([r[f"{a:.0f}"]["shares"] / r["ordered"] for r in rows]))} for a in AGES} if rows else {}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["coverage", "quote-age"])
    ap.add_argument("--sessions", type=int, default=30)
    ap.add_argument("--first", default=R.JUDGE[0])
    ap.add_argument("--last", default=R.JUDGE[1])
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if market_busy():
        raise SystemExit("market hours: the paper session keeps its quota")
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret, http=read_only(_http))
    get, client = (lambda p: broker._call("GET", p)), Client(key, secret)
    r = coverage(client, get, a.first, a.last) if a.cmd == "coverage" else quote_age(client, get, a.sessions)
    r["requests"] = client.requests
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(r, f, separators=(",", ":"), default=float)
    print(json.dumps({k: (v[:40] if isinstance(v, list) else v) for k, v in r.items() if k not in ("rows", "days")}, indent=1, default=float))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
