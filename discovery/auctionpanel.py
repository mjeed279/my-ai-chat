"""The official opening and closing auctions of every share of the panel: price and dollars, one row a day.
    python -m discovery.auctionpanel --panel P --out out      (writes out/auctions.npz, prices adjusted like the panel's)"""
import argparse
import os
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from trading.alpaca_data import next_token
from trading.flow import Client


def best(rows, marks):
    """The auction's own print (O, 6) if there is one, else the exchange's official price (Q, M); the largest of its kind."""
    for m in marks:
        x = [r for r in rows or [] if r.get("c") == m and r.get("p")]
        if x:
            r = max(x, key=lambda r: r.get("s") or 0)
            return r["p"], (r.get("s") or 0) * r["p"], m
    return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    z = np.load(a.panel)
    days, names, factor = z["days"], z["names"], z["c"] / z["raw"]
    at, base = {d: i for i, d in enumerate(days)}, {}
    for j, s in enumerate(names):
        base.setdefault(s.split("#")[0], []).append(j)
    F = {k: np.full((len(days), len(names)), np.nan, np.float32) for k in ("ao", "ac", "vo", "vc")}
    client, marks, kinds = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=175), {"o": ("O", "Q"), "c": ("6", "M")}, {}

    def batch(part):
        q, seen, n = {"symbols": ",".join(part), "start": str(days[0]), "end": str(days[-1]), "limit": 10000, "feed": "sip", "asof": "-"}, set(), 0
        while True:
            for wait in (30, 60, 60, 120, 0):               # another download may be using the same quota
                try:
                    page = client.get("https://data.alpaca.markets/v2/stocks/auctions?" + urllib.parse.urlencode(q))
                    break
                except urllib.error.HTTPError as e:
                    if e.code != 429 or not wait:
                        raise
                    time.sleep(wait)
            for s, rows in (page.get("auctions") or {}).items():
                for r in rows:
                    i = at.get(r["d"])
                    if i is None:
                        continue
                    j = next((j for j in base[s] if np.isfinite(factor[i, j])), None)
                    if j is None:
                        continue
                    n += 1
                    for k in "oc":
                        x = best(r.get(k), marks[k])
                        if x:
                            F["a" + k][i, j], F["v" + k][i, j] = x[0] * factor[i, j], x[1]
                            kinds[x[2]] = kinds.get(x[2], 0) + 1
            token = next_token(page, seen)
            if not token:
                return n
            q["page_token"] = token
    todo = sorted(base)
    with ThreadPoolExecutor(8) as ex:
        for k, n in enumerate(ex.map(batch, [todo[i:i + 20] for i in range(0, len(todo), 20)])):
            if k % 20 == 0:
                print(k, n, client.requests, "requests", flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez(os.path.join(a.out, "auctions.npz"), days=days, names=names, **F)
    have = np.isfinite(z["c"])
    print(f"auctions: open {np.isfinite(F['ao'])[have].mean():.3f}, close {np.isfinite(F['ac'])[have].mean():.3f} of the stock days; prints {kinds}; {client.requests} requests")


if __name__ == "__main__":
    main()
