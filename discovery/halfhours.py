"""Half-hour bars of the 600 most traded shares of each month (chosen by what was known at the end of the month before).

    python -m discovery.halfhours --panel data/panel.npz --out data/half.npz

Shape days x 13 x companies: open, close, dollar volume of each half hour. Raw prices: only moves within a day are made from them."""
import argparse
import os
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np

from trading.alpaca_data import DATA_URL, NY, next_token
from trading.flow import Client

TOP = 600


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--last", default="2021-12-31")
    ap.add_argument("--first", default="")
    ap.add_argument("--top", type=int, default=TOP)
    ap.add_argument("--rate", type=int, default=175)
    a = ap.parse_args(argv)
    from discovery.signals import Panel
    p = Panel(a.panel)
    months = sorted({d[:7] for d in p.days if d <= a.last})[4:]
    months = [m for m in months if m >= a.first]
    want = {}
    for m in months:
        t = int(np.searchsorted(p.days, m)) - 1
        want[m] = np.flatnonzero((p.place[t] < a.top) & p.universe[t]).tolist() + np.flatnonzero(p.etf & np.isfinite(p.c[t])).tolist()
    cols = sorted({j for v in want.values() for j in v})
    col, at, T = {j: k for k, j in enumerate(cols)}, {d: i for i, d in enumerate(p.days)}, len(p.days)
    F = {k: np.full((T, 13, len(cols)), np.nan, np.float32) for k in "ocv"}
    client = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=a.rate)

    def month(m):
        days = [d for d in p.days if d[:7] == m]
        sym = {p.names[j].split("#")[0]: col[j] for j in want[m]}
        s = list(sym)
        for i in range(0, len(s), 100):
            seen = set()
            q = {"symbols": ",".join(s[i:i + 100]), "timeframe": "30Min", "start": days[0] + "T00:00:00Z", "end": days[-1] + "T23:59:59Z", "feed": "sip", "adjustment": "raw", "asof": "-", "limit": 10000}
            while True:
                for wait in (30, 60, 60, 120, 0):
                    try:
                        page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
                        break
                    except urllib.error.HTTPError as e:
                        if e.code != 429 or not wait:
                            raise
                        time.sleep(wait)
                for name, rows in (page.get("bars") or {}).items():
                    for r in rows:
                        x = datetime.fromisoformat(r["t"].replace("Z", "+00:00")).astimezone(NY)
                        k = (x.hour * 60 + x.minute - 570) // 30
                        d = at.get(f"{x:%Y-%m-%d}")
                        if 0 <= k < 13 and d is not None:
                            F["o"][d, k, sym[name]], F["c"][d, k, sym[name]], F["v"][d, k, sym[name]] = r["o"], r["c"], r["v"] * r["vw"]
                token = next_token(page, seen)
                if not token:
                    break
                q["page_token"] = token
        return m
    with ThreadPoolExecutor(8) as ex:
        for m in ex.map(month, months):
            if m.endswith("-01"):
                print(m, client.requests, "requests", flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez(os.path.join(a.out, "half.npz"), days=p.days, names=p.names[cols], cols=np.array(cols), etf=p.etf[cols], **F)
    print(f"half hours: {len(cols)} companies and funds, {len(months)} months, {client.requests} requests, {np.isfinite(F['c']).mean():.3f} of the table filled")


if __name__ == "__main__":
    main()
