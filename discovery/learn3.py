"""Round 3: learned on, and paid at, the official auction prices. Signals of the evening t; the day from the opening to the closing
auction of t+1, the night from there to the opening auction of t+2. New blocks from the auctions themselves.

    python -m discovery.learn3 --panel P --part 0/6 --last 2021-12-31 --out out      (day, night) x (trees seeds 1, 2 / deeper)
Writes the predictions too, so that the book can be built without fitting again."""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.risk import Neutral

JOBS = [("day", 6, 1), ("night", 6, 1), ("day", 6, 2), ("night", 6, 2), ("day", 4, 1), ("night", 4, 1)]


class Auctions:
    def __init__(self, path, p):
        z = np.load(path)
        n = len(p.days)
        assert (z["days"][:n] == p.days).all() and (z["names"] == p.names).all()
        self.ao, self.ac, self.vo, self.vc = (z[k][:n] for k in ("ao", "ac", "vo", "vc"))
        for a, b in ((self.ao, p.o), (self.ac, p.c)):
            a[~(np.abs(a / b - 1) < 0.2)] = np.nan                           # a print 20 % away from the tape is an error of the record
        self.no_close = np.isfinite(p.c) & ~np.isfinite(self.ac)
        f = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)])                  # noqa: E731
        self.day = self.ac / self.ao - 1
        self.night = self.ao / G.lag(self.ac, 1) - 1
        self.move = {"day": np.nan_to_num(f(self.day)), "night": np.nan_to_num(f(f(self.night)))}
        self.can = {"day": np.isfinite(f(self.day)), "night": np.isfinite(f(self.ac))}
        out = np.where(np.isfinite(self.ac), self.ac, p.c)                    # no closing auction (halted, say): out at the last price of the tape, never forgotten
        self.paid = {"day": np.nan_to_num(f(out / self.ao - 1)), "night": np.nan_to_num(f(f(np.where(np.isfinite(self.ao), self.ao, p.o) / G.lag(self.ac, 1) - 1)))}
        self.fills = {"day": np.isfinite(f(self.ao)), "night": np.isfinite(f(self.ac))}                  # known at the auction itself: no print, no trade
        for m in self.move.values():                                          # what is learned from; what is paid is never cut
            m[np.abs(m) > 1] = 0
        lv = lambda x: np.log(x + 1)                                                                      # noqa: E731
        self.blocks = {"a_day1": self.day, "a_night1": self.night, "a_open_gap": p.o / self.ao - 1, "a_vo": lv(self.vo) - lv(p.adv), "a_vc": lv(self.vc) - lv(p.adv), "a_vc_shock": self.vc / G.lag(G.rmean(self.vc, 21), 1),
                       "a_vo_shock": self.vo / G.lag(G.rmean(self.vo, 21), 1), "a_vc_share21": G.rmean(self.vc, 21) / G.rmean(p.v, 21), "a_vo_share21": G.rmean(self.vo, 21) / G.rmean(p.v, 21), "a_vc_share1": self.vc / p.v,
                       "a_close_vwap": self.ac / p.w - 1, "a_open_vwap": p.w / self.ao - 1}
        for w in (3, 5, 10, 21, 63, 126, 252):
            self.blocks[f"a_day{w}"], self.blocks[f"a_night{w}"] = G.rsum(self.day, w), G.rsum(self.night, w)


def since(x, cap=80):
    """Sessions since the last event, today 0."""
    out, n = np.full(x.shape, np.nan, np.float32), np.full(x.shape[1], np.nan, np.float32)
    for t in range(len(x)):
        n = np.where(x[t] > 0, 0, n + 1)
        out[t] = np.where(n <= cap, n, np.nan)
    return out


def announced(p, over=.002):
    """Rows of the days whose opening price is not comparable with the close before: a split, or a dividend over 0.2 % (both announced before)."""
    f = p.c / p.raw
    with np.errstate(all="ignore"):
        return np.abs(f / G.lag(f, 1) - 1) > over


def morning_blocks(path, p, a, what, pit=False):
    """The morning of t+1 before its opening auction, in row t (for ``day``); for ``night`` also that opening itself, long known by then."""
    z, n = np.load(path), len(p.days)
    assert (z["names"] == p.names).all() and (z["days"][:n] == p.days[:len(z["days"])]).all()
    get = lambda k: np.vstack([z[k][:n], np.full((max(0, n - len(z["days"])), len(p.names)), np.nan, np.float32)])                   # noqa: E731
    next_ = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)])                                              # noqa: E731
    factor, before, vol = p.c / p.raw, G.lag(p.c, 1), G.rstd(p.ret, 63)
    last, volume, mean, first = get("p912"), get("v912"), get("w912"), get("first")
    gap = last * factor / before - 1
    if pit:                                                                                # raw price against raw price; nothing that was adjusted later
        gap = last / G.lag(p.raw, 1) - 1
        gap = np.where(np.abs(gap) > .3, np.nan, gap) if pit == 2 else np.where(announced(p), np.nan, gap)      # 2: a split is only what can be seen at 09:12
    gap[np.abs(gap) > 1] = np.nan
    x = {"m_gap": gap, "m_gap_vwap": last / mean - 1, "m_gap_way": last / first - 1, "m_volume": np.log(np.nan_to_num(volume) + 1) - np.log(G.lag(p.adv, 1) + 1), "m_volume_shock": np.log(np.nan_to_num(volume) + 1e4) - np.log(G.lag(G.rmean(np.nan_to_num(volume), 21), 1) + 1e4)}
    x["m_quiet_gap"] = gap / (1 + np.nan_to_num(volume) / (G.lag(p.adv, 1) * .01 + 1))
    if what == "night":
        x["m_open"], x["m_open_after_gap"] = a.ao / before - 1, a.ao / (last * factor) - 1
    out = {k: next_(v.astype(np.float32)) for k, v in x.items()}
    g = out["m_gap"]
    out["m_gap_vol"], out["m_gap_turn"], out["m_gap_more"], out["m_gap_day"] = g / vol, g - p.ret, g * np.sign(p.ret), g / vol + p.day / vol
    out["m_gap_mom5"], out["m_gap_size"] = g / vol + G.rsum(p.ret, 5) / vol, np.abs(g) / vol
    return out


def late_blocks(path, p, a):
    """For the night only: the price of t+1 at 15:33, in row t. Decided before 15:50, bought in the closing auction, sold in the next opening one."""
    z, n = np.load(path), len(p.days)
    assert (z["names"] == p.names).all() and (z["days"][:n] == p.days[:len(z["days"])]).all()
    get = lambda k: np.vstack([z[k][:n], np.full((max(0, n - len(z["days"])), len(p.names)), np.nan, np.float32)])                   # noqa: E731
    next_ = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)]).astype(np.float32)                           # noqa: E731
    now, before, vol = get("price") * p.c / p.raw, G.lag(p.c, 1), G.lag(G.rstd(p.ret, 63), 1)
    day, whole, gap = now / a.ao - 1, now / before - 1, a.ao / before - 1
    for x in (day, whole, gap):
        x[np.abs(x) > 2] = np.nan
    spike = np.log(np.nan_to_num(get("dollars")) + 1e3) - np.log(G.lag(G.rmean(np.nan_to_num(get("dollars")), 21), 1) + 1e3)
    x = {"l_day": day, "l_whole": whole, "l_day_vol": day / vol, "l_whole_vol": whole / vol, "l_size": np.abs(whole) / vol, "l_turn": day * -np.sign(gap), "l_tug": gap - day, "l_dollars": spike, "l_spike": day / vol * spike,
         "l_mom5": whole + G.lag(G.rsum(p.ret, 4), 1), "l_mom21": whole + G.lag(G.rsum(p.ret, 20), 1), "l_mom252": whole + G.lag(G.rsum(p.ret, 251), 1), "l_after": whole - G.lag(p.ret, 1), "l_day3": day + G.lag(a.blocks["a_day3"], 1), "l_day21": day + G.lag(a.blocks["a_day21"], 1),
         "l_high": now / G.lag(G.rmax(p.h, 20), 1) - 1, "l_low": now / -G.lag(G.rmax(-p.l, 20), 1) - 1, "l_high252": now / G.lag(G.rmax(p.h, 252), 1) - 1}
    return {k: next_(v) for k, v in x.items()}


def headline_blocks(path, p):
    """Row t: the headlines from 09:12 of day t to 09:12 of t+1, those since the close apart; which kinds, how unusual, and gaps with and without news."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    z, ny = np.load(path), ZoneInfo("America/New_York")
    T, N = p.ret.shape
    clock = lambda h, m: np.array([int(datetime(int(d[:4]), int(d[5:7]), int(d[8:10]), h, m, tzinfo=ny).timestamp()) for d in map(str, p.days)])       # noqa: E731
    morning, close = clock(9, 12), clock(16, 0)
    row = np.searchsorted(morning, z["at"], "left") - 1                                    # published at 09:12 sharp or before: known that morning
    ok = (row >= 0) & (row < T - 1)
    at, j, many, bits, row = z["at"][ok], z["col"][ok], z["many"][ok], z["bits"][ok], row[ok]
    eps, est = z["eps"][ok], z["est"][ok]
    fresh, own = at >= close[row], many <= 3

    def table(m, w=None):
        out = np.zeros((T, N), np.float32)
        np.add.at(out, (row[m], j[m]), 1 if w is None else w[m])
        return out
    names, out = [str(k) for k in z["kinds"]], {}
    new, old, lists = table(fresh & own), table(~fresh & own), table(~own)
    out["h_new"], out["h_day"], out["h_lists"] = new, old, lists
    every = new + old
    usual = G.lag(G.rmean(every, 63), 1)
    out["h_unusual"], out["h_all5"], out["h_all21"] = every / (usual + .05), G.rsum(every, 5), G.rsum(every, 21)
    for i, k in enumerate(names):
        m = (bits >> i & 1 > 0) & (own | (k == "movers"))
        a, b = table(m & fresh), table(m & ~fresh)
        out[f"h_{k}_new"], out[f"h_{k}_day"], out[f"h_{k}_5"] = a, b, G.rsum(a + b, 5)
    got = np.isfinite(eps) & np.isfinite(est) & own
    n, d = table(got), table(got, np.nan_to_num(np.clip((eps - est) / np.maximum(np.abs(est), .05), -3, 3)))
    surprise = np.where(n > 0, d / np.maximum(n, 1), 0)
    out["h_surprise"], out["h_surprise21"] = surprise, G.rsum(surprise, 21)
    res = out["h_results_new"] + out["h_results_day"]
    out["h_since_results"] = since(res, 70)
    out["h_tone"] = sum(out[f"h_{k}_{w}"] for k in ("beat", "raise", "upgrade", "target_up", "deal", "contract") for w in ("new", "day")) - sum(out[f"h_{k}_{w}"] for k in ("miss", "lower", "downgrade", "target_down", "offering", "trouble") for w in ("new", "day"))
    return {k: np.asarray(v, np.float32) for k, v in out.items()}, new > 0, every > 0


def own_part(x, q, vol):
    """What is left of a move after what the shares have in common that day (the risk model's bets, fitted on the shares that have a value)."""
    out = np.full(x.shape, np.nan, np.float32)
    for t in np.flatnonzero(q.ok.any(1)):
        n = q.ok[t]
        j = q.idx[t, n]
        v = np.clip(x[t, j] / q.vol[t, n], -8, 8)
        ok = np.isfinite(v)
        if ok.sum() < 60:
            continue
        A = q.Q[t, n][ok].astype(np.float64)
        w = v[ok].astype(np.float64)
        b = np.linalg.solve(A.T @ A + 1e-3 * np.eye(A.shape[1]), A.T @ np.clip(w, -3, 3))
        out[t, j[ok]] = w - A @ b
    return out


def alone_blocks(p, a, q, extra, late):
    """Moves without the crowd: the gap, yesterday's day, night and last half hour, each as the share's own part; and how they add up."""
    vol, x = G.rstd(p.ret, 63), {"ret": p.ret, "day": a.day, "night": a.night}
    if "m_gap" in extra:
        x["gap"] = extra["m_gap"]
    if late:
        z, n = np.load(late), len(p.days)
        price = np.vstack([z["price"][:n], np.full((max(0, n - len(z["days"])), len(p.names)), np.nan, np.float32)]) * p.c / p.raw
        x["last"], x["till_late"] = a.ac / price - 1, price / a.ao - 1
    out = {f"o_{k}": own_part(v, q, vol) for k, v in x.items()}
    for k in ("ret", "day", "night") + (("last",) if late else ()):
        for w in (3, 5, 10, 21):
            out[f"o_{k}{w}"] = G.rsum(out[f"o_{k}"], w)
    if "gap" in x:
        g = np.nan_to_num(out["o_gap"])
        out["o_gap_ret"], out["o_gap_day"], out["o_gap_5"], out["o_gap_size"] = g + out["o_ret"], g + out["o_day"], g + out["o_ret5"], np.abs(out["o_gap"])
        out["o_gap_against"] = g * np.sign(np.nan_to_num(out["o_ret"]))
        if late:
            out["o_gap_last"] = g + out["o_last"]
    shock = np.log(p.v / G.lag(p.adv, 1))
    out["o_ret_volume"], out["o_day_volume"] = out["o_ret"] * shock, out["o_day"] * shock
    return {k: np.asarray(v, np.float32) for k, v in out.items()}


def news_blocks(path, p):
    """Filings, insiders, short selling. A share without news is plain zero, not unknown."""
    z, n = np.load(path), len(p.days)
    assert (z["days"][:n] == p.days).all() and (z["names"] == p.names).all()
    f = {k: z[k][:n].astype(np.float32) for k in z.files if k not in ("days", "names")}
    out, res = {}, f["results"] > 0 if "results" in f else None
    if "offexchange" in f:
        x = f["offexchange"] / p.v
        for w in (1, 5, 21):
            out[f"n_off{w}"] = G.rmean(x, w)
        out["n_off_new"] = x - G.lag(G.rmean(x, 21), 1)
    if res is not None:
        _filings(out, f, p, res)
    x = f["short"]
    for w in (1, 3, 5, 21):
        out[f"n_short{w}"] = G.rmean(x, w)
    out["n_short_new"], out["n_short_shock"] = x - G.lag(G.rmean(x, 21), 1), (x - G.lag(G.rmean(x, 63), 1)) / (G.rstd(x, 63) + 1e-3)
    out["n_short_up"] = np.where(p.ret > 0, 1, -1) * out["n_short_new"]
    return {k: np.asarray(v, np.float32) for k, v in out.items()}


def _filings(out, f, p, res):
    out["n_results"], out["n_since_results"] = res, since(f["results"])
    was = lambda x: np.where(res, x, 0).astype(np.float32)                                              # noqa: E731
    for name, x in (("ret", p.ret), ("night", p.night), ("day", p.day), ("volume", p.v / G.lag(p.adv, 1))):      # the move of the day the results came out
        e = np.where(G.lag(f["results"], 1) > 0, x, np.nan)
        out[f"n_first_{name}"] = np.where(out["n_since_results"] <= 60, fill(e, 60), 0)
    out["n_results_day"] = was(p.ret)
    for k in ("other8k", "report", "offering", "holder", "late"):
        out[f"n_{k}1"], out[f"n_{k}10"] = f[k] > 0, G.rsum(f[k], 10)
    for w in (1, 5, 21, 63):
        b, s = G.rsum(f["bought"], w), G.rsum(f["sold"], w)
        out[f"n_bought{w}"], out[f"n_sold{w}"], out[f"n_net{w}"] = b / p.adv, s / p.adv, (b - s) / p.adv
        out[f"n_buyers{w}"] = G.rsum(f["buyers"], w)


def fill(x, most):
    out, n = x.copy(), np.zeros(x.shape[1])
    for t in range(1, len(x)):
        new = np.isfinite(x[t])
        n = np.where(new, 0, n + 1)
        out[t] = np.where(new, x[t], np.where(n <= most, out[t - 1], np.nan))
    return out


def features(p, a, ti, ni, extra=None):
    names = list(G.NAMES) + list(a.blocks) + list(extra or {})
    X = np.empty((len(ti), len(names)), np.float16)
    for k, name in enumerate(names):
        x = p.prim(name) if name in G.PRIM else a.blocks[name] if name in a.blocks else extra[name]
        X[:, k] = np.nan_to_num(G.crank(x, p.universe)[ti, ni])
        p._memo.clear()
    return X, names


def target(a, q, what):
    y = np.take_along_axis(a.move[what], q.idx, 1) / q.vol
    y = np.where(q.ok, np.clip(y, -8, 8), 0)
    y -= np.einsum("tnk,tk->tn", q.Q, np.einsum("tnk,tn->tk", q.Q, y))
    return np.clip(y, -5, 5) / 3


def paid(a, w, what, bps):
    w = np.where(a.fills[what], w, 0)
    g = np.abs(w).sum(1)
    return (w * a.paid[what]).sum(1), 2 * g * bps * 1e-4 + g * S.SEC + np.maximum(-w, 0).sum(1) * S.BORROW * (what == "night")


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("part", "0/6"), ("last", "2021-12-31"), ("out", "out"), ("news", ""), ("pre", ""), ("late", ""), ("heads", ""), ("jobs", ""), ("weight", 0.0), ("alone", 0), ("pit", 0), ("holdout", ""), ("silent", 0), ("window", 99), ("refit", 12), ("first", 2), ("iterations", 600)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT and a.holdout != "opened-once-after-the-review":
        raise SystemExit("these years are kept back")
    silent = bool(a.silent or a.holdout)                                          # the judged years: predictions, and not a word on how good they are
    from catboost import CatBoostRegressor
    i = int(a.part.split("/")[0])
    jobs = [(w, int(d), int(z)) for w, d, z in (x.split(":") for x in a.jobs.split(","))] if a.jobs else JOBS
    what, depth, seed = jobs[i]
    p, t0 = G.Panel(a.panel, last=a.last), time.time()
    au, q = Auctions(a.auctions, p), Neutral(p)
    y = target(au, q, what)
    ti, pi = np.nonzero(q.ok)
    ni, y = q.idx[ti, pi], y[ti, pi].astype(np.float32)
    fine = au.can[what][ti, ni]
    heavy = np.clip(q.vol[ti, pi] / 0.025, .2, 4) ** a.weight                      # the wide movers pay for their costs: learn them harder
    extra = (news_blocks(a.news, p) if a.news else {}) | (morning_blocks(a.pre, p, au, what, a.pit) if a.pre else {}) | (late_blocks(a.late, p, au) if a.late and what == "night" else {})
    if a.heads:
        h, new, every = headline_blocks(a.heads, p)
        vol = G.rstd(p.ret, 63)
        for k, x in (("ret", p.ret / vol), ("day", p.day / vol), ("volume", np.log(p.v / G.lag(p.adv, 1)))) + ((("gap", extra["m_gap_vol"]),) if a.pre else ()):
            on = new if k == "gap" else every
            h[f"h_{k}_told"], h[f"h_{k}_untold"] = np.where(on, x, 0).astype(np.float32), np.where(on, 0, x).astype(np.float32)
        h["h_tone_ret"] = h["h_tone"] * (extra["m_gap_vol"] if a.pre else p.ret / vol)
        extra |= h
    if a.alone:
        extra |= alone_blocks(p, au, q, extra, a.late)
    X, names = features(p, au, ti, ni, extra)
    print(f"{X.shape} in {time.time() - t0:.0f} s", flush=True)
    years, pred = np.array([f"{d[:4]}.{(int(d[5:7]) - 1) // a.refit + 1}" for d in p.days]), np.full(p.ret.shape, np.nan, np.float32)
    begin = sorted({d[:4] for d in p.days[260:]})[a.first]
    for year in sorted(y for y in set(years) if y[:4] >= begin):                  # a period of ``refit`` months, learned from all before it
        first = int(np.flatnonzero(years == year)[0])
        tr, te = np.flatnonzero((ti < first - 4) & (ti >= first - 252 * a.window) & fine), np.flatnonzero(years[ti] == year)
        c = CatBoostRegressor(iterations=a.iterations, depth=depth, learning_rate=0.03, l2_leaf_reg=50, subsample=0.4, rsm=0.25, bootstrap_type="Bernoulli", random_seed=seed, thread_count=-1, verbose=False)
        c.fit(X[tr].astype(np.float32), y[tr], sample_weight=heavy[tr] if a.weight else None)
        f = c.predict(X[te].astype(np.float32))
        pred[ti[te], ni[te]] = f
        if silent:
            print(f"{what} depth {depth} {year}: learned, {time.time() - t0:.0f} s", flush=True)
            continue
        print(f"{what} depth {depth} {year}: correlation {np.corrcoef(f, y[te])[0, 1]:.4f}, {time.time() - t0:.0f} s; " + str(sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), names))[::-1][:8]), flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"pred-{what}-{depth}-{seed}.npz"), days=p.days, pred=pred.astype(np.float16))
    if silent:
        return
    start = int(np.flatnonzero(np.isfinite(pred).any(1))[0])
    days, sig, rows = p.days[start:-2], G.crank(pred, p.universe), []
    ys = np.array([d[:4] for d in days])
    for tail in (0.0, 0.8, 0.9, 0.95, 0.98):
        g, one = (x[start:-2] for x in paid(au, q.weights(sig, tail), what, 1.0))
        for bps in (0, 1, 2, 3):
            x = g - (one + 2 * (bps - 1) * 1e-4 if bps else 0)
            rows.append({"what": what, "depth": depth, "seed": seed, "tail": tail, "bps_a_side": bps, "net": round(float(1e4 * x.mean()), 2), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / x.std() * 252 ** .5), 2), "years": {str(z): round(float(1e4 * x[ys == z].mean()), 2) for z in sorted(set(ys))}})
            print(json.dumps(rows[-1]))
    with open(os.path.join(a.out, f"learn3-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
