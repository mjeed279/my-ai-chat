"""Before the opening: the last price and the dollars traded from 07:00 to 09:12 (and to 09:27) New York time, for each day's universe.

    python -m discovery.premarket --panel P --out out --last 2021-12-31        (writes out/pre.npz)

09:12 is what a free account knows at 09:27 (its full tape is 15 minutes late), in time for an order to the opening auction (09:28).
Prices are raw; row t is the morning of day t; names are those of the evening before."""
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


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--last", default="2021-12-31")
    ap.add_argument("--first", default="2016-02-01")
    a = ap.parse_args(argv)
    from discovery.signals import Panel
    p = Panel(a.panel, last=a.last)
    T, N = p.ret.shape
    F = {k: np.full((T, N), np.nan, np.float32) for k in ("p912", "p927", "v912", "v927", "w912", "first")}
    client = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=175)

    def day(t):
        d = str(p.days[t])
        want = {str(p.names[j]).split("#")[0]: j for j in np.flatnonzero((p.universe[t - 1] | p.etf) & np.isfinite(p.c[t]))}
        s, rows = sorted(want), {}
        z = lambda h: datetime.fromisoformat(f"{d}T{h}:00").replace(tzinfo=NY).isoformat()                          # noqa: E731
        for i in range(0, len(s), 300):
            q, seen = {"symbols": ",".join(s[i:i + 300]), "timeframe": "1Min", "start": z("07:00"), "end": z("09:26"), "feed": "sip", "adjustment": "raw", "asof": "-", "limit": 10000}, set()
            while True:
                for wait in (5, 30, 60, 120, 0):
                    try:
                        page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
                        break
                    except urllib.error.HTTPError as e:
                        if e.code not in (429, 500, 502, 503, 504) or not wait:
                            raise
                        time.sleep(wait)
                for name, bars in (page.get("bars") or {}).items():
                    rows.setdefault(name, []).extend((datetime.fromisoformat(r["t"].replace("Z", "+00:00")).astimezone(NY).strftime("%H:%M"), r["c"], r["v"], r["vw"], r["o"]) for r in bars)
                token = next_token(page, seen)
                if not token:
                    break
                q["page_token"] = token
        for name, x in rows.items():
            j, x = want[name], sorted(x)
            F["first"][t, j] = x[0][4]
            for k, end in (("912", "09:11"), ("927", "09:26")):                                 # the bar of 09:11 ends at 09:12
                y = [r for r in x if r[0] <= end]
                if y:
                    v = sum(r[2] for r in y)
                    F["p" + k][t, j], F["v" + k][t, j] = y[-1][1], sum(r[2] * r[3] for r in y)
                    if k == "912" and v:
                        F["w912"][t, j] = F["v912"][t, j] / v
        return t
    todo = [t for t in range(1, T) if p.days[t] >= a.first]
    with ThreadPoolExecutor(8) as ex:
        for t in ex.map(day, todo):
            if t % 100 == 0:
                print(p.days[t], client.requests, "requests", flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "pre.npz"), days=p.days, names=p.names, **F)
    u = np.vstack([np.zeros((1, N), bool), p.universe[:-1]]) & np.isfinite(p.c)
    u[:todo[0]] = False
    print(f"before the opening: {np.isfinite(F['p912'])[u].mean():.3f} of the universe has a price by 09:12, {np.isfinite(F['p927'])[u].mean():.3f} by 09:27; {client.requests} requests")


if __name__ == "__main__":
    main()
