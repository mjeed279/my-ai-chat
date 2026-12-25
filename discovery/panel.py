"""The daily panel: every ordinary share that Alpaca knows, also those gone since, 2016 to today.

    python -m discovery.panel --out data/panel.npz

Raw prices decide who is eligible (a price adjusted today knows later splits); adjusted ones make the returns.
Tickers are read as they were that day (``asof=-``). A gap of more than ten sessions in a ticker begins a new company.
Known hole, said with every result: companies that Alpaca's asset list and its corporate actions both leave out.
"""
import argparse
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np

from trading.alpaca_data import DATA_URL, next_token
from trading.fills import read_only
from trading.flow import Client
from trading.paper import AlpacaPaper, _http
from trading.scanner_data import FUND, GONE, SYMBOL, Identity, actions

START, GAP, TOP, ADV = "2016-01-01", 10, 1500, 60
ETFS = ("SPY QQQ IWM DIA MDY EFA EEM TLT IEF SHY LQD HYG GLD SLV USO UNG XLE XLF XLK XLV XLI XLY XLP XLU XLB XLRE XLC SMH XBI KRE XOP XHB XRT ITB IYR VNQ "
        "GDX GDXJ FXI EWZ EWJ EWG EWU INDA MCHI VXX UVXY SVXY TQQQ SQQQ SPXL SPXS SOXL SOXS UPRO SPXU TNA TZA USMV MTUM QUAL VLUE SPLV ARKK JNK AGG BND TIP UUP FXE FXY DBC DBA").split()


def fetch(client, symbols, end, adjustment):
    def batch(part):
        out, seen = {}, set()
        q = {"symbols": ",".join(part), "timeframe": "1Day", "start": START, "end": end, "feed": "sip", "adjustment": adjustment, "asof": "-", "limit": 10000}
        while True:
            page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
            for s, rows in (page.get("bars") or {}).items():
                out.setdefault(s, []).extend((r["t"][:10], r["o"], r["h"], r["l"], r["c"], r["v"], r.get("n") or 0, r.get("vw") or r["c"]) for r in rows)
            token = next_token(page, seen)
            if not token:
                return out
            q["page_token"] = token
    res = {}
    with ThreadPoolExecutor(6) as ex:
        for i, r in enumerate(ex.map(batch, [symbols[i:i + 100] for i in range(0, len(symbols), 100)])):
            res.update(r)
            if i % 10 == 0:
                print(f"{adjustment}: batch {i}, {len(res)} tickers with bars, {client.requests} requests", flush=True)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--end", default=str(date.today() - timedelta(days=1)))
    a = ap.parse_args(argv)
    key, secret = os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"]
    broker, client = AlpacaPaper(key, secret, http=read_only(_http)), Client(key, secret, per_min=170)
    assets = []
    for status in ("active", "inactive"):
        assets += broker._call("GET", f"/v2/assets?asset_class=us_equity&status={status}")
    who = Identity(actions(client, GONE, START, a.end))
    by = {}
    for x in assets:                                        # an active asset wins the ticker over one that is gone
        if x["symbol"] not in by or x["status"] == "active":
            by[x["symbol"]] = x
    stocks = {s for s, x in by.items() if SYMBOL.match(s) and x["exchange"] != "ARCA" and not FUND.search(x.get("name") or "")}
    unnamed = {s for s in who.departed if SYMBOL.match(s) and s not in by}
    symbols = sorted(stocks | unnamed) + [s for s in ETFS if s not in stocks]
    print(f"{len(assets)} assets, {len(stocks)} shares by name, {len(unnamed)} departed without a name", flush=True)
    raw = fetch(client, symbols, a.end, "raw")
    days = sorted({r[0] for r in raw["SPY"]})
    at = {d: i for i, d in enumerate(days)}
    keep, T = {}, len(days)
    for s, rows in raw.items():                             # who was ever among the most traded, by what was known then
        dv = np.zeros(T)
        for r in rows:
            if r[0] in at:
                dv[at[r[0]]] = r[4] * r[5]
        keep[s] = dv
    names = sorted(keep)
    dv = np.stack([keep[s] for s in names], 1).astype(np.float32)
    c = np.cumsum(np.vstack([np.zeros((1, dv.shape[1])), dv]), 0)
    adv = np.full_like(dv, 0)
    adv[ADV - 1:] = (c[ADV:] - c[:-ADV]) / ADV
    part = np.argsort(-adv, 1)[:, :TOP]
    ever = np.unique(part[ADV:])
    chosen = sorted({names[i] for i in ever} | (set(ETFS) & set(names)))
    print(f"{len(names)} with bars, {len(chosen)} ever among the {TOP} most traded, {T} sessions", flush=True)
    adj = fetch(client, chosen, a.end, "all")
    F = {k: np.full((T, len(chosen)), np.nan, np.float32) for k in ("o", "h", "l", "c", "v", "n", "w", "raw")}
    for j, s in enumerate(chosen):
        for r in adj.get(s, ()):
            if r[0] in at:
                i = at[r[0]]
                for k, x in zip("ohlcvnw", r[1:]):
                    F[k][i, j] = x
        for r in raw[s]:
            if r[0] in at:
                F["raw"][at[r[0]], j] = r[4]
        F["v"][:, j] = np.where(F["raw"][:, j] > 0, dv[:, names.index(s)], np.nan)      # dollars, which no adjustment changes
    out = {k: [] for k in F}                                 # one column a company, not a ticker
    label = []
    for j, s in enumerate(chosen):
        d = np.flatnonzero(np.isfinite(F["c"][:, j]))
        if not len(d):
            continue
        cut = [0, *(np.flatnonzero(np.diff(d) > GAP) + 1), len(d)]
        for n, (x, y) in enumerate(zip(cut, cut[1:])):
            if y - x < ADV:
                continue
            for k in F:
                col = np.full(T, np.nan, np.float32)
                col[d[x:y]] = F[k][d[x:y], j]
                out[k].append(col)
            label.append(s if n == len(cut) - 2 else f"{s}#{n}")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    np.savez(a.out, days=np.array(days), names=np.array(label), etf=np.array([x.split("#")[0] in ETFS for x in label]),
             active=np.array([by.get(x.split("#")[0], {}).get("status") == "active" and "#" not in x for x in label]),
             **{k: np.stack(v, 1) for k, v in out.items()})
    alive = sum(by.get(x.split("#")[0], {}).get("status") == "active" and "#" not in x for x in label)
    print(f"panel: {T} sessions {days[0]}..{days[-1]}, {len(label)} companies and funds, {len(label) - alive} not traded any more, {client.requests} requests")


if __name__ == "__main__":
    main()
