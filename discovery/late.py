"""The price at 15:33 New York time of each day's universe: what a free account knows at 15:48, in time for the closing auction (15:50).
    python -m discovery.late --panel P --out out --last 2021-12-31        (writes out/late.npz: raw price, dollars of 15:29 to 15:33)"""
import argparse
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np

from trading.alpaca_data import DATA_URL, NY, next_token
from trading.flow import Client


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--last", default="2021-12-31")
    ap.add_argument("--first", default="2016-02-01")
    ap.add_argument("--rate", type=int, default=60)
    a = ap.parse_args(argv)
    from discovery.signals import Panel
    p = Panel(a.panel, last=a.last)
    T, N = p.ret.shape
    price, dollars = np.full((T, N), np.nan, np.float32), np.full((T, N), np.nan, np.float32)
    client = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=a.rate)

    def day(t):
        d = str(p.days[t])
        want = {str(p.names[j]).split("#")[0]: j for j in np.flatnonzero((p.universe[t - 1] | p.etf) & np.isfinite(p.c[t]))}
        s, z = sorted(want), lambda h: datetime.fromisoformat(f"{d}T{h}:00").replace(tzinfo=NY).isoformat()
        for i in range(0, len(s), 400):
            q, seen = {"symbols": ",".join(s[i:i + 400]), "timeframe": "1Min", "start": z("15:29"), "end": z("15:32"), "feed": "sip", "adjustment": "raw", "asof": "-", "limit": 10000}, set()
            while True:
                page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
                for name, bars in (page.get("bars") or {}).items():
                    j, x = want[name], sorted(bars, key=lambda r: r["t"])
                    price[t, j], dollars[t, j] = x[-1]["c"], sum(r["v"] * r["vw"] for r in x)
                token = next_token(page, seen)
                if not token:
                    break
                q["page_token"] = token
        return t
    todo = [t for t in range(1, T) if p.days[t] >= a.first]
    with ThreadPoolExecutor(4) as ex:
        for t in ex.map(day, todo):
            if t % 100 == 0:
                print(p.days[t], client.requests, "requests", flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "late.npz"), days=p.days, names=p.names, price=price, dollars=dollars)
    u = np.vstack([np.zeros((1, N), bool), p.universe[:-1]]) & np.isfinite(p.c)
    u[:todo[0]] = False
    print(f"late: {np.isfinite(price)[u].mean():.3f} of the universe has a price at 15:33; {client.requests} requests")


if __name__ == "__main__":
    main()
