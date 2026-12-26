"""One old idea and nothing else: an index fund that closed low after falling days is worth more over the next days. All of its plain forms.

    python -m discovery.revert --long data/long.npz --last 2023-12-31 --out out

Score of a fund at the close = average of three known measures, each 0 to 1: where the day closed in its range (low = 1), RSI of two days
(low = 1), the fall of three days in units of volatility. No measure is chosen by its result. Bought when the score is over a threshold; the
wish of each day lives ``hold`` days. Sizes by equal risk, gross at most 1 (no leverage). At the next opening, or at that very close."""
import argparse
import itertools
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G

SETS = {"us": "SPY QQQ IWM DIA MDY".split(), "sectors": "XLE XLF XLK XLV XLI XLY XLP XLU XLB SMH IBB KRE XHB XRT IYR ITB".split(), "world": "EFA EEM FXI EWZ EWJ EWG EWU EWY EWT EWA EWC EWH EWS EWM EWW INDA VGK".split(), "other": "TLT IEF LQD HYG GLD SLV USO GDX".split()}
SETS["shares"] = SETS["us"] + SETS["sectors"] + SETS["world"]
SETS["all"] = SETS["shares"] + SETS["other"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", ""), ("long", "data/long.npz"), ("last", "2023-12-31"), ("out", "out")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    z = np.load(a.long)
    n = int(np.searchsorted(z["days"], a.last, "right"))
    names, days = list(map(str, z["names"])), z["days"][:n]
    c, o, h, l, raw = (z[k][:n] for k in ("c", "o", "h", "l", "raw"))
    r = np.vstack([np.full((1, c.shape[1]), np.nan), c[1:] / c[:-1] - 1])
    vol = G.rstd(r, 63)
    up, dn = np.maximum(r, 0), np.maximum(-r, 0)
    ibs, rsi = (c - l) / (h - l + 1e-9), G.rmean(up, 2) / (G.rmean(up, 2) + G.rmean(dn, 2) + 1e-9)
    low = 1 - (ibs + rsi + np.clip(.5 + G.rsum(r, 3) / (vol * 3 ** .5) / 4, 0, 1)) / 3
    trend = c / G.rmean(c, 200) > 1
    f = lambda x, k: np.vstack([x[k:], np.full((k, x.shape[1]), np.nan)])                                # noqa: E731
    paid = {"next opening": f(o, 2) / f(o, 1) - 1, "same close": f(c, 1) / c - 1}
    side_cost = np.maximum(.005 / np.maximum(np.nan_to_num(raw, nan=20), 1), .5e-4) + .5e-4                                     # half a cent or half a bp, and half a bp for the push
    spy = names.index("SPY")
    ir = names.index("^IRX")
    cash = np.nan_to_num(np.where(np.isfinite(c[:, ir]), c[:, ir], np.nan), nan=0) / 100 / 252
    rows = []
    for (g, fs), th, hold, form, filt, when in itertools.product(SETS.items(), (.6, .7, .8), (1, 3, 5), ("long", "long-short", "long-hedged"), ("", "over 200 days"), paid):
        j = [names.index(s) for s in fs if s in names]
        y = np.nan_to_num(paid[when][:, j])
        ok = np.isfinite(vol[:, j]) & np.isfinite(paid[when][:, j]) & np.isfinite(low[:, j])
        want = (low[:, j] > th).astype(float)
        if form == "long-short":
            want -= low[:, j] < 1 - th
        if filt:
            want = np.where(trend[:, j] == (want > 0), want, 0) if form == "long-short" else want * trend[:, j]
        want = np.where(ok, want, 0)
        if hold > 1:
            want = sum(np.vstack([np.zeros((k, len(j))), want[:len(want) - k]]) for k in range(hold)) / hold
        risk = 1 / np.maximum(np.nan_to_num(vol[:, j], nan=1), .003)
        w = want * risk * .01 / 3                                                                        # a fund that fell: a third of one percent a day of risk
        w /= np.maximum(np.abs(w).sum(1, keepdims=True), 1)
        cost = (np.abs(np.diff(w, axis=0, prepend=np.zeros((1, len(j))))) * side_cost[:, j]).sum(1)
        x = (w * y).sum(1)
        if form == "long-hedged":
            b = np.nan_to_num(0 + G.rcorr(r[:, j], np.repeat(r[:, [spy]], len(j), 1), 126) * vol[:, j] / vol[:, [spy]])
            hw = (w * b).sum(1)
            x = x - hw * np.nan_to_num(paid[when][:, spy])
            cost = cost + np.abs(np.diff(hw, prepend=0)) * side_cost[:, spy]
        cost = cost + np.maximum(-w, 0).sum(1) * S.BORROW
        first = int(np.searchsorted(days, "1996-01-01" if g == "us" else "2000-01-01"))
        d = days[first:-3]
        x, cost, m, gross = x[first:-3], cost[first:-3], np.nan_to_num(paid[when][first:-3, spy]), np.abs(w).sum(1)[first:-3]
        net, net2 = x - cost - gross * 0, x - 2 * cost
        A = np.column_stack([np.ones(len(m)), m])
        beta = np.linalg.lstsq(A, net, rcond=None)[0][1]
        own = net - beta * m
        eq = np.cumsum(net)
        per = {p: round(float(1e4 * own[(d >= p0) & (d < p1)].mean()), 2) for p, p0, p1 in (("-2003", "1990", "2004"), ("04-08", "2004", "2009"), ("09-13", "2009", "2014"), ("14-18", "2014", "2019"), ("19-21", "2019", "2022"), ("22-23", "2022", "2024"))}
        rows.append({"funds": g, "over": th, "hold": hold, "form": form, "filter": filt, "at": when, "net_bps": round(float(1e4 * net.mean()), 2), "t": round(S.tstat(net, 10), 2), "t2": round(S.tstat(net2, 10), 2), "sharpe": round(float(net.mean() / net.std() * 252 ** .5), 2), "beta": round(float(beta), 2), "alpha_bps": round(float(1e4 * own.mean()), 2), "t_alpha": round(S.tstat(own, 10), 2),
                     "t_alpha2": round(S.tstat(own - cost, 10), 2), "sharpe_alpha": round(float(own.mean() / own.std() * 252 ** .5), 2), "gross": round(float(gross.mean()), 2), "drawdown": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 1), "bps_of_traded": round(float(1e4 * net.sum() / (gross.sum() + 1e-9)), 1), "alpha_by_time": per, "no_best_1pct": round(float(1e4 * np.sort(own)[:-len(own) // 100].sum() / len(own)), 2)})
    os.makedirs(a.out, exist_ok=True)
    json.dump(rows, open(os.path.join(a.out, "revert.json"), "w"))
    t = np.array([r["t_alpha2"] for r in rows])
    print(f"{len(rows)} forms; t of the part above the market, costs doubled: median {np.median(t):.2f}, over 2: {(t > 2).mean():.2f}, over 3: {(t > 3).mean():.2f}")
    for form, when in itertools.product(("long", "long-short", "long-hedged"), paid):
        for r in sorted((r for r in rows if r["form"] == form and r["at"] == when), key=lambda r: -r["t_alpha2"])[:6]:
            print(json.dumps(r))


if __name__ == "__main__":
    main()
