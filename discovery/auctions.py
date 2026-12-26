"""Is the first and the last price of the daily bar the price of the auction? 150 shares of the universe, four quarters.
    python -m discovery.auctions --panel P --out out"""
import argparse
import json
import os
import urllib.parse

import numpy as np

from discovery.signals import Panel
from trading.alpaca_data import next_token
from trading.flow import Client

QUARTERS = (("2017-02-01", "2017-04-28"), ("2019-05-01", "2019-07-31"), ("2020-09-01", "2020-11-30"), ("2021-08-02", "2021-10-29"))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    p, rng = Panel(a.panel, last="2021-12-31"), np.random.default_rng(7)
    client = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=60)
    res = {}
    for first, last in QUARTERS:
        t = int(np.searchsorted(p.days, first))
        for lo, hi in ((0, 200), (200, 500), (500, 1000)):
            j = rng.choice(np.flatnonzero(p.universe[t] & (p.place[t] >= lo) & (p.place[t] < hi)), 50, replace=False)
            sym, d = {p.names[x].split("#")[0]: x for x in j}, {"o": [], "c": []}
            q, seen, had, days = {"symbols": ",".join(sym), "start": first, "end": last, "limit": 10000, "feed": "sip", "asof": "-"}, set(), {"o": 0, "c": 0}, 0
            raw_o = p.o / p.c * p.raw                                                       # the day's own ratio: no adjustment in it
            while True:
                page = client.get("https://data.alpaca.markets/v2/stocks/auctions?" + urllib.parse.urlencode(q))
                for s, rows in (page.get("auctions") or {}).items():
                    for r in rows:
                        i = int(np.searchsorted(p.days, r["d"]))
                        if i >= len(p.days) or p.days[i] != r["d"] or not np.isfinite(p.raw[i, sym[s]]):
                            continue
                        days += 1
                        for k, mine in (("o", raw_o), ("c", p.raw)):
                            x = [z for z in r.get(k) or [] if z.get("c") in ("Q", "O", "M", "6", "5")]
                            if x:
                                had[k] += 1
                                best = max(x, key=lambda z: z["s"])
                                d[k].append((1e4 * (mine[i, sym[s]] / best["p"] - 1), best["s"] * best["p"]))
                token = next_token(page, seen)
                if not token:
                    break
                q["page_token"] = token
            for k in "oc":
                x = np.array([z[0] for z in d[k]])
                v = np.array([z[1] for z in d[k]])
                res[f"{first[:4]} rank {lo}-{hi} {'open' if k == 'o' else 'close'}"] = {"stock_days": days, "with_auction": had[k], "same_price": round(float((np.abs(x) < .5).mean()), 3), "median_abs_bps": round(float(np.median(np.abs(x))), 2),
                    "p90_abs_bps": round(float(np.quantile(np.abs(x), .9)), 2), "mean_bps": round(float(np.clip(x, -300, 300).mean()), 2), "auction_dollars_p10_p50": [round(float(z)) for z in np.quantile(v, [.1, .5])]} if len(x) else {"stock_days": days, "with_auction": 0}
    os.makedirs(a.out, exist_ok=True)
    json.dump(res, open(os.path.join(a.out, "auctions.json"), "w"), indent=1)
    for k, v in res.items():
        print(k, json.dumps(v))


if __name__ == "__main__":
    main()
