"""Thirty years of funds and indexes: when is it worth holding one, when is it not, and what does the rest of the world say about it?

    python -m discovery.longrun --panel P --out out --stage get            (daily history from Yahoo, writes out/long.npz)
    python -m discovery.longrun --long out/long.npz --out out --stage test --last 2021-12-31

A rule: a condition (own past, volatility index, bonds, credit, gold, dollar, calendar), alone or inside a second one, seen at a close; the fund
is held from the next opening for 1 to 20 days. What counts is what it earns ABOVE holding the same fund all the time with the same average
size (timing), so a rising market proves nothing. Signs are found on the first half of a fund's days and judged on the second."""
import argparse
import itertools
import json
import os
import time
import urllib.error
import urllib.request

import numpy as np

from discovery import score as S
from discovery import signals as G

TRADED = ("SPY QQQ IWM DIA MDY EFA EEM TLT IEF SHY LQD HYG AGG TIP GLD SLV USO XLE XLF XLK XLV XLI XLY XLP XLU XLB VNQ SMH IBB KRE XHB XRT GDX FXI EWZ EWJ EWG EWU EWY EWT EWA EWC EWH EWS EWM EWW INDA VGK VWO IYR XME XOP OIH ITB").split()
TOLD = "^GSPC ^NDX ^RUT ^VIX ^VIX3M ^VXN ^SKEW ^TNX ^IRX ^TYX DX-Y.NYB GC=F CL=F HG=F".split()


def get(out):
    rows = {}
    for s in TRADED + TOLD:
        u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(s)}?period1=0&period2=1704067200&interval=1d&events=div%2Csplit"      # ends with 2023: later years stay unseen
        for k in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (research; github.com/mjeed279/my-ai-chat)"}), timeout=60) as r:
                    x = json.load(r)["chart"]["result"][0]
                break
            except (urllib.error.HTTPError, OSError, KeyError, TypeError) as e:
                print(s, repr(e)[:100], flush=True)
                time.sleep(5 * (k + 1))
        else:
            continue
        q = x["indicators"]["quote"][0]
        d = [time.strftime("%Y-%m-%d", time.gmtime(t + x["meta"].get("gmtoffset", -18000))) for t in x["timestamp"]]
        f = lambda v: np.array([np.nan if y is None else y for y in v], float)                                          # noqa: E731
        c = f(q["close"])
        adj = f(x["indicators"]["adjclose"][0]["adjclose"]) if "adjclose" in x["indicators"] else c
        rows[s] = (d, *(f(q[k]) * adj / c for k in ("open", "high", "low")), adj, f(q["volume"]), c)
        time.sleep(1)
    days = sorted(set(rows["^GSPC"][0]))
    at = {d: i for i, d in enumerate(days)}
    F = {k: np.full((len(days), len(rows)), np.nan) for k in ("o", "h", "l", "c", "v", "raw")}
    for j, (d, *xs) in enumerate(rows.values()):
        i = [(at[y], n) for n, y in enumerate(d) if y in at]
        a, b = np.array(i).T
        for k, x in zip(F, xs):
            F[k][a, j] = x[b]
    os.makedirs(out, exist_ok=True)
    np.savez_compressed(os.path.join(out, "long.npz"), days=np.array(days), names=np.array(list(rows)), **F)
    print(f"long history: {len(rows)} of {len(TRADED + TOLD)} series, {days[0]} to {days[-1]}; first days " + str({s: rows[s][0][0] for s in list(rows)[:12]}))


def conditions(z, days):
    """name -> (T,) or (T, assets) boolean at the close; thresholds come from the past only (rolling ranks)."""
    names = list(map(str, z["names"]))
    c, h, l, o, v = (z[k] for k in ("c", "h", "l", "o", "v"))
    ix = {s: names.index(s) for s in names}
    r = np.vstack([np.full((1, c.shape[1]), np.nan), c[1:] / c[:-1] - 1])
    T = len(days)
    own = {}
    up, dn = np.maximum(r, 0), np.maximum(-r, 0)
    for w in (2, 5, 14):
        a = G.rmean(up, w) / (G.rmean(up, w) + G.rmean(dn, w) + 1e-12)
        own |= {f"rsi{w}<{k}": a < k / 100 for k in (5, 10, 20, 30)} | {f"rsi{w}>{k}": a > k / 100 for k in (70, 80, 90, 95)}
    ibs = (c - l) / (h - l + 1e-12)
    own |= {f"ibs<{k}": ibs < k / 100 for k in (10, 20)} | {f"ibs>{k}": ibs > k / 100 for k in (80, 90)}
    vol = G.rstd(r, 21)
    for w in (1, 3, 5, 10, 21):
        q = G.rsum(r, w) / (vol * w ** .5 + 1e-9)
        own |= {f"fell{w}_{k}": q < -k for k in (1, 1.5, 2)} | {f"rose{w}_{k}": q > k for k in (1, 1.5, 2)}
    for w in (20, 50, 100, 200):
        m = c / G.rmean(c, w) - 1
        own |= {f"over_ma{w}": m > 0, f"under_ma{w}": m < 0}
    for w in (63, 126, 252):
        own |= {f"mom{w}_up": G.rsum(r, w) > 0, f"mom{w}_down": G.rsum(r, w) < 0}
    for w in (10, 20, 50):
        own |= {f"new_low{w}": c <= -G.rmax(-c, w) + 1e-12, f"new_high{w}": c >= G.rmax(c, w) - 1e-12}
    run = np.zeros(c.shape)
    for t in range(1, T):
        run[t] = np.where(r[t] < 0, np.minimum(run[t - 1], 0) - 1, np.maximum(run[t - 1], 0) + 1)
    own |= {f"down_days{k}": run <= -k for k in (2, 3, 4, 5)} | {f"up_days{k}": run >= k for k in (3, 4, 5)}
    own |= {"wild": vol > G.rmean(vol, 252), "calm": vol < G.rmean(vol, 252), "wide_day": (h - l) / c > 2 * G.rmean((h - l) / c, 21), "narrow_day": (h - l) / c < .5 * G.rmean((h - l) / c, 21), "gap_down": o / np.vstack([c[:1], c[:-1]]) - 1 < -vol, "gap_up": o / np.vstack([c[:1], c[:-1]]) - 1 > vol, "heavy": v > 1.5 * G.rmean(v, 21), "light": v < .6 * G.rmean(v, 21)}

    def rank(x, w=252):
        out = np.full(T, np.nan)
        for t in range(w, T):
            y = x[t - w:t + 1]
            if np.isfinite(y).sum() > .8 * w and np.isfinite(x[t]):
                out[t] = np.nanmean(y <= x[t])
        return out
    world = {}
    s = lambda n: c[:, ix[n]] if n in ix else np.full(T, np.nan)                                                  # noqa: E731
    look = {"vix": s("^VIX"), "vix_term": s("^VIX") / s("^VIX3M"), "vix_1d": s("^VIX") / np.r_[np.nan, s("^VIX")[:-1]], "vix_5d": s("^VIX") / np.r_[[np.nan] * 5, s("^VIX")[:-5]], "vix_gap": s("^VIX") / 100 / 252 ** .5 - vol[:, ix["^GSPC"]], "skew": s("^SKEW"), "ten_year_21d": s("^TNX") - np.r_[[np.nan] * 21, s("^TNX")[:-21]], "curve": s("^TNX") - s("^IRX"),
            "short_rate_63d": s("^IRX") - np.r_[[np.nan] * 63, s("^IRX")[:-63]], "credit_21d": G.rsum(r[:, [ix["HYG"]]] - r[:, [ix["IEF"]]], 21)[:, 0], "credit_5d": G.rsum(r[:, [ix["HYG"]]] - r[:, [ix["IEF"]]], 5)[:, 0], "bonds_5d": G.rsum(r[:, [ix["TLT"]]], 5)[:, 0], "bonds_21d": G.rsum(r[:, [ix["TLT"]]], 21)[:, 0], "gold_21d": G.rsum(r[:, [ix["GLD"]]], 21)[:, 0],
            "small_large_21d": G.rsum(r[:, [ix["^RUT"]]] - r[:, [ix["^GSPC"]]], 21)[:, 0], "tech_21d": G.rsum(r[:, [ix["^NDX"]]] - r[:, [ix["^GSPC"]]], 21)[:, 0], "defensive_21d": G.rsum(r[:, [ix["XLU"]]] + r[:, [ix["XLP"]]] - r[:, [ix["XLY"]]] - r[:, [ix["XLK"]]], 21)[:, 0], "copper_gold_21d": G.rsum(r[:, [ix["HG=F"]]] - r[:, [ix["GC=F"]]], 21)[:, 0] if "HG=F" in ix and "GC=F" in ix else s("none"),
            "dollar_21d": G.rsum(r[:, [ix["DX-Y.NYB"]]], 21)[:, 0] if "DX-Y.NYB" in ix else s("none"), "stock_bond_corr": G.rcorr(r[:, [ix["^GSPC"]]], r[:, [ix["TLT"]]], 63)[:, 0], "breadth": np.nanmean(own["over_ma50"][:, :len(TRADED)], 1), "sp_5d": G.rsum(r[:, [ix["^GSPC"]]], 5)[:, 0], "sp_1d": r[:, ix["^GSPC"]], "sp_252d": G.rsum(r[:, [ix["^GSPC"]]], 252)[:, 0]}
    for n, x in look.items():
        q = rank(x)
        world |= {f"{n}_low": q < .2, f"{n}_verylow": q < .1, f"{n}_high": q > .8, f"{n}_veryhigh": q > .9}
    month, day, wd = np.array([int(d[5:7]) for d in days]), np.array([int(d[8:]) for d in days]), np.array([np.datetime64(d).astype("datetime64[D]").view("int64") for d in days])
    week = (wd + 3) % 7                                                               # Monday 0
    first = np.r_[True, month[1:] != month[:-1]]
    k = np.zeros(T, int)                                                               # sessions since the month began
    for t in range(1, T):
        k[t] = 0 if first[t] else k[t - 1] + 1
    # days to the end of the month are counted from the calendar, not from what came later: 21 sessions is the rule of thumb
    left = np.array([np.busday_count(d, (np.datetime64(d[:7]) + 1).astype("datetime64[D]")) for d in days]) - 1
    world |= {f"month_end{i}": left == i for i in range(0, 6)} | {f"month_start{i}": k == i for i in range(0, 5)} | {f"weekday{i}": week == i for i in range(5)} | {"turn_of_month": (left <= 1) | (k <= 1), "expiry_week": (day >= 15) & (day <= 21), "winter": (month >= 11) | (month <= 4), "before_long_break": np.r_[np.diff(wd) > 3, False] & False}
    return r, own, world


def test(a):
    z = dict(np.load(a.long))
    n = int(np.searchsorted(z["days"], a.last, "right"))
    z = {k: (v[:n] if k in ("days", "o", "h", "l", "c", "v", "raw") else v) for k, v in z.items()}
    days, names = [str(d) for d in z["days"]], [str(s) for s in z["names"]]
    r, own, world = conditions(z, days)
    T, traded = len(days), [names.index(s) for s in TRADED if s in names]
    one = np.vstack([z["o"][2:] / z["o"][1:-1] - 1, np.full((2, r.shape[1]), np.nan)])                      # from the opening of t+1 to that of t+2
    rows, tests, over = [], 0, np.zeros(9, int)
    pairs = [(x, None) for x in (*own, *world)] + [(x, y) for x in own for y in world] + [(x, y) for x, y in itertools.product(own, ("over_ma200", "under_ma200", "wild", "calm", "mom252_up", "mom252_down")) if x != y] + list(itertools.combinations(world, 2))
    pairs = pairs[int(a.part.split("/")[0])::int(a.part.split("/")[1])]
    cost = 1e-4                                                                                                  # a side: half a cent or the auction, 1 bp is dear for these funds
    for j in traded:
        y = one[:, j]
        good = np.flatnonzero(np.isfinite(y) & np.isfinite(G.lag(z["c"], 252)[:, j]))
        if len(good) < 1500:
            continue
        lo, hi = good[0], good[-1] + 1
        base = np.nan_to_num(y[lo:hi])
        base = np.clip(base, -.25, .25)
        half = (hi - lo) // 2
        col = {k: x[lo:hi, j] for k, x in own.items()} | {k: x[lo:hi] for k, x in world.items()}
        for x, w in pairs:
            on = (col[x] if w is None else col[x] & col[w]).astype(np.float64)
            m = on.mean()
            if m < .01 or m > .9:
                continue
            for hold in (1, 2, 5, 10, 20):
                pos = on if hold == 1 else np.convolve(on, np.ones(hold) / hold)[:len(on)]
                dev = pos - pos.mean()
                g = dev * (base - base.mean())
                t = g.mean() / (g.std() + 1e-12) * len(g) ** .5
                tests += 1
                over[:int(min(8, abs(t))) + 1] += 1
                if abs(t) < 3.3:
                    continue
                side = np.sign((dev[:half] * (base[:half] - base[:half].mean())).sum())
                turn = np.abs(np.diff(pos, prepend=0))
                net = side * dev * base - turn * cost                                                          # timing above the constant holding, from the first half's sign
                rows.append({"fund": names[j], "rule": x + ("" if w is None else " & " + w), "hold": hold, "sign": int(side), "t": round(float(abs(t)), 2), "t_nw": round(abs(S.tstat(g, max(5, hold))), 2), "t_second_half": round(S.tstat(net[half:], max(5, hold)), 2), "t_net2": round(S.tstat(net - turn * cost, max(5, hold)), 2), "days_in": round(float(pos.mean()), 3),
                             "bps_a_day_in": round(float(1e4 * (side * dev * base).sum() / pos.sum()), 1), "from": days[lo]})
    os.makedirs(a.out, exist_ok=True)
    rows.sort(key=lambda x: -x["t_nw"])
    json.dump({"tests": tests, "over": over.tolist(), "rows": rows[:20000]}, open(os.path.join(a.out, f"longrun-{a.part.split('/')[0]}.json"), "w"))
    print(f"{tests} tests; |t| over 0..8 {over.tolist()}")
    for x in rows[:25]:
        print(json.dumps(x))


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("out", "out"), ("stage", "test"), ("long", "out/long.npz"), ("last", "2021-12-31"), ("part", "0/1")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    get(a.out) if a.stage == "get" else test(a)


if __name__ == "__main__":
    main()
