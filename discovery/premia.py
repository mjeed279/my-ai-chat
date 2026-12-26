"""Many small known premia in one account, each in its textbook form with one setting, chosen before looking. Thirty years of funds.

    python -m discovery.premia --long data/long.npz --last 2023-12-31 --out out

Every sleeve gives weights at a close, traded at the next opening and counted from there. Each sleeve is brought to the same risk by its own past
(126 days, its own returns), the sleeves are added in equal parts, the sum is brought to 8 % a year by its own past, gross at most 1. The gain is
above cash: what is long gives up the bill rate, what is short pays 0.5 % a year more. Costs: half a spread and the push, once and twice.
The one number that counts is the sum; the sleeves are told to know what it is made of."""
import argparse
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G

BROAD = "SPY QQQ IWM EFA EEM EWJ TLT IEF LQD HYG GLD SLV USO GDX VNQ".split()
SECTORS = "XLE XLF XLK XLV XLI XLY XLP XLU XLB".split()
WORLD = "EWZ EWJ EWG EWU EWY EWT EWA EWC EWH EWS EWM EWW FXI INDA".split()
US = "SPY QQQ IWM DIA MDY".split()


def sleeves(c, h, l, days, names):
    ix = {s: j for j, s in enumerate(names)}
    T, N = c.shape
    r = np.vstack([np.full((1, N), np.nan), c[1:] / c[:-1] - 1])
    vol = np.maximum(G.rstd(r, 63), .002)
    ago = lambda k: np.vstack([np.full((k, N), np.nan), c[:-k]])                                          # noqa: E731
    W = {}

    def put(name, funds, x):
        w = np.zeros((T, N))
        j = [ix[s] for s in funds if s in ix]
        w[:, j] = np.nan_to_num(x[:, j] / vol[:, j])
        W[name] = w

    def ranks(x, funds, a=None):
        """-1 to 1 across the funds that have a value."""
        j = [ix[s] for s in funds if s in ix]
        y, out = x[:, j], np.zeros((T, N))
        have = np.isfinite(y)
        n = have.sum(1, keepdims=True)
        k = np.argsort(np.argsort(np.where(have, y, np.inf), 1), 1)
        out[:, j] = np.where(have & (n >= 6), 2 * (k + .5) / np.maximum(n, 1) - 1, 0)
        return out
    weekly = lambda x: x[np.arange(T) // 5 * 5]                                                           # noqa: E731
    # 1 trend of each market: one, three and twelve months
    put("trend", BROAD, weekly(sum(np.sign(c / ago(k) - 1) for k in (21, 63, 252)) / 3))
    # 2 last year's winners go on: sectors, countries (the last month left out)
    past = ago(21) / ago(252) - 1
    put("sector momentum", SECTORS, weekly(ranks(past, SECTORS)))
    put("country momentum", WORLD, weekly(ranks(past, WORLD)))
    # 3 what went too far in five years comes back
    put("country value", WORLD, weekly(-ranks(ago(252) / ago(1260) - 1, WORLD)))
    # 4 the fallen index (round 21: score over .8, five days, both ways with the 200-day trend)
    up, dn = np.maximum(r, 0), np.maximum(-r, 0)
    low = 1 - ((c - l) / (h - l + 1e-9) + G.rmean(up, 2) / (G.rmean(up, 2) + G.rmean(dn, 2) + 1e-9) + np.clip(.5 + G.rsum(r, 3) / (vol * 3 ** .5) / 4, 0, 1)) / 3
    trend = c / G.rmean(c, 200) > 1
    x = np.where((low > .8) & trend, 1., np.where((low < .2) & ~trend, -1., 0))
    put("fallen index", US, sum(np.vstack([np.zeros((k, N)), x[:T - k]]) for k in range(5)) / 5)
    # 5 the turn of the month: held for the last session of a month and the first three; the calendar is known ahead
    month = np.array([d[:7] for d in days])
    left = np.array([np.sum(month[t:t + 25] == month[t]) - 1 for t in range(T)])                          # sessions of this month after this one
    gone = np.array([np.sum(month[max(0, t - 25):t + 1] == month[t]) for t in range(T)])
    # the weight of row t works from the opening of t+1 to that of t+2
    full = np.arange(T) < T - 25
    turn = full & ((left == 1) | (left == 0) | (gone <= 2))
    put("turn of the month", ["SPY", "IWM"], np.repeat(turn[:, None] * 1., N, 1))
    # 6 bonds in the last week of a month
    put("bonds, end of month", ["TLT", "IEF"], np.repeat((full & (left >= 1) & (left <= 5))[:, None] * 1., N, 1))
    # 7 the volatility curve: calm ahead = hold shares
    v, v3 = c[:, ix["^VIX"]], c[:, ix["^VIX3M"]] if "^VIX3M" in ix else np.full(T, np.nan)
    put("volatility curve", ["SPY"], np.repeat(np.where(np.isfinite(v3), np.clip((v3 / v - 1) / .1, -1, 1), 0)[:, None], N, 1))
    # 8 a steep curve pays for holding bonds
    steep = c[:, ix["^TNX"]] - c[:, ix["^IRX"]]
    put("bond carry", ["TLT", "IEF"], weekly(np.repeat(np.clip(steep / 2, -1, 1)[:, None], N, 1)))
    # 9 quiet sectors against wild ones, no market left
    spy = np.repeat(r[:, [ix["SPY"]]], N, 1)
    beta = G.rcorr(r, spy, 252) * G.rstd(r, 252) / G.rstd(spy, 252)
    j = [ix[s] for s in SECTORS]
    w = np.zeros((T, N))
    k = ranks(beta, SECTORS)[:, j]
    lo, hi = np.maximum(-k, 0), np.maximum(k, 0)
    b = np.nan_to_num(beta[:, j], nan=1)
    w[:, j] = lo / np.maximum((lo * b).sum(1, keepdims=True), .1) - hi / np.maximum((hi * b).sum(1, keepdims=True), .1)
    W["quiet sectors"] = weekly(w)
    # 10 credit follows shares: high yield after a good month of shares
    put("credit follows", ["HYG", "LQD"], weekly(np.repeat(np.sign(c[:, [ix["SPY"]]] / ago(21)[:, [ix["SPY"]]] - 1), N, 1)))
    return W


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", ""), ("long", "data/long.npz"), ("last", "2023-12-31"), ("out", "out")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    z = np.load(a.long)
    n = int(np.searchsorted(z["days"], a.last, "right"))
    names, days = list(map(str, z["names"])), list(map(str, z["days"][:n]))
    c, o, h, l, raw = (z[k][:n].astype(float) for k in ("c", "o", "h", "l", "raw"))
    T, N = c.shape
    f = lambda x, k: np.vstack([x[k:], np.full((k, N), np.nan)])                                           # noqa: E731
    paid = f(o, 2) / f(o, 1) - 1
    paid = np.where(np.abs(paid) < .4, paid, np.nan)
    side = np.maximum(.005 / np.maximum(np.nan_to_num(raw, nan=20), 1), .5e-4) + .5e-4
    bill = np.array([z["c"][:n, names.index("^IRX")]]).T
    for t in range(1, T):
        bill[t] = bill[t] if np.isfinite(bill[t]) else bill[t - 1]
    bill = np.nan_to_num(bill) / 100 / 252
    W = sleeves(c, h, l, np.array(days), names)

    def run(w, times):
        w = np.where(np.isfinite(paid), w, 0)
        return (w * (np.nan_to_num(paid) - bill)).sum(1) - times * (np.abs(np.diff(w, axis=0, prepend=np.zeros((1, N)))) * side).sum(1) - np.maximum(-w, 0).sum(1) * .005 / 252

    def level(w, aim, most=None):
        """To a yearly risk of ``aim`` by its own last 126 results, those already known at the close of t (row t-2 ended at the opening of t)."""
        x = (np.where(np.isfinite(paid), w, 0) * np.nan_to_num(paid)).sum(1)
        s = np.full(T, np.nan)
        for t in range(130, T):
            y = x[t - 127:t - 1]
            if (y != 0).sum() > 15:
                s[t] = y.std() * 252 ** .5
        w = w * np.nan_to_num(aim / np.maximum(s, 1e-9))[:, None]
        g = np.abs(w).sum(1, keepdims=True)
        return w / np.maximum(g / most, 1) if most else w
    first, spy = int(np.searchsorted(days, "1996-01-01")), names.index("SPY")
    m = np.nan_to_num(paid[:, spy]) - bill[:, 0]
    parts = (("96-02", "1996", "2003"), ("03-07", "2003", "2008"), ("08-12", "2008", "2013"), ("13-17", "2013", "2018"), ("18-20", "2018", "2021"), ("21-23", "2021", "2024"))

    def tell(name, w):
        d = np.array(days)[first:-3]
        x, x2, k = run(w, 1)[first:-3], run(w, 2)[first:-3], m[first:-3]
        on = np.abs(w).sum(1)[first:-3] > 0
        b = float(np.cov(x, k)[0, 1] / k.var())
        eq = np.cumsum(x)
        print(json.dumps({"sleeve": name, "year_%": round(25200 * x[on].mean(), 2), "year2_%": round(25200 * x2[on].mean(), 2), "t": round(S.tstat(x[on], 10), 2), "t2": round(S.tstat(x2[on], 10), 2), "t2_without_market": round(S.tstat((x2 - b * k)[on], 10), 2), "sharpe": round(float(x[on].mean() / x[on].std() * 252 ** .5), 2),
                          "beta": round(b, 2), "gross": round(float(np.abs(w).sum(1)[first:-3][on].mean()), 2), "turn_a_day": round(float(np.abs(np.diff(w, axis=0)).sum(1)[first:-3].mean()), 3), "drawdown_%": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 1),
                          "sharpe2_by_part": {q: round(float(x2[(d >= p) & (d < e)].mean() / max(x2[(d >= p) & (d < e)].std(), 1e-9) * 252 ** .5), 2) for q, p, e in parts}}), flush=True)
        return x
    L = {k: level(w, .10) for k, w in W.items()}
    X = np.array([tell(k, w) for k, w in L.items()])
    print("correlation, mean off the diagonal:", round(float((np.corrcoef(X).sum() - len(X)) / len(X) / (len(X) - 1)), 3))
    live = np.maximum(sum((np.abs(w).sum(1) > 0).astype(int) for w in L.values()), 1)[:, None]
    both = sum(L.values()) / live
    tell("ALL, equal parts, no limit on gross", level(both, .08))
    tell("ALL, equal parts, gross at most 1", level(both, .08, 1.0))
    flat = np.zeros((T, N))
    flat[:, spy] = 1
    tell("shares held all the time", flat)
    tell("shares held, 8 % risk", level(flat, .08, 1.0))


if __name__ == "__main__":
    main()
