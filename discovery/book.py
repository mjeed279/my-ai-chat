"""From predictions to a book that an account of 100,000 dollars could hold: only names whose expected move is worth the fee.

    python -m discovery.book --panel P --auctions A --preds DIR --last 2021-12-31 --out out

Expected move of a share = prediction x 3 x its volatility (the model's own unit). A name is traded when that is over ``edge`` bp;
equal risk per name, at most ``cap`` of the equity in one, gross at most 1, neutral to the common movements. Every number is told
at 0, 1, 2 and 3 bp a side, by year, for longs and shorts, without the best 1 % of days and of trades, and by liquidity."""
import argparse
import glob
import itertools
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions
from discovery.risk import Neutral


def told(x, days):
    ys, eq = np.array([d[:4] for d in days]), np.cumsum(x)
    return {"bps": round(float(1e4 * x.mean()), 2), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / (x.std() + 1e-12) * 252 ** .5), 2), "annual_pct": round(float(100 * x.mean() * 252), 1), "drawdown_pct": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 1),
            "without_best_1pct_days": round(float(1e4 * np.sort(x)[:-max(1, len(x) // 100)].sum() / len(x)), 2), "years": {str(y): round(float(1e4 * x[ys == y].mean()), 2) for y in sorted(set(ys))}}


RULES = ("all", "no_ssr", "calm_shorts", "calm", "liquid", "long_spy", "short_spy")


def allowed(p, rule):
    """(may be bought, may be sold short), known at the evening. Shorts are the doubtful half: a broker lends the easy names only,
    and nobody may hit the bid the day after a fall of 10 %."""
    yes, vol = np.ones(p.ret.shape, bool), G.rstd(p.ret, 63)
    ssr = p.c / G.lag(p.c, 1) - 1 <= -0.095
    ssr |= p.l / G.lag(p.c, 1) - 1 <= -0.095
    old = np.isfinite(G.lag(p.c, 250))
    calm = old & (vol < 0.045) & (p.raw > 10) & (G.rsum(p.ret, 21) < 0.5)
    return {"all": (yes, yes), "no_ssr": (yes, ~ssr), "calm_shorts": (yes, calm & ~ssr), "calm": (calm, calm & ~ssr), "liquid": (p.place < 300, (p.place < 300) & ~ssr), "long_spy": (yes, ~yes), "short_spy": (~yes, calm & ~ssr)}[rule]


def weights(pred, q, p, edge, cap=0.02, rule="all"):
    """T x N. The hedge against the common bets is spread over the traded names only; the one-sided rules hedge their beta with SPY."""
    buy, sell = allowed(p, rule)
    spy = int(np.flatnonzero(p.names == "SPY")[0]) if rule.endswith("_spy") else None
    beta = np.clip(np.nan_to_num(p.beta(126), nan=1), 0, 3)
    T = len(pred)
    out = np.zeros(pred.shape, np.float32)
    for t in np.flatnonzero(np.isfinite(pred).any(1)):
        n = q.ok[t]
        j, v = q.idx[t, n], q.vol[t, n]
        e = np.nan_to_num(pred[t, j]) * 3 * v * 1e4
        on = ((e > edge) & buy[t, j]) | ((e < -edge) & sell[t, j])
        if on.sum() < (5 if spy is not None else 20):
            continue
        if spy is not None:
            w = np.sign(e[on]) / v[on]
            w = np.clip(w / np.abs(w).sum() / 2, -cap, cap)
            out[t, j[on]] = w
            out[t, spy] -= np.clip((w * beta[t, j[on]]).sum(), -.5, .5)
            continue
        s, A = np.where(on, np.sign(e), 0)[on], q.Q[t, n][on]
        k, _ = np.linalg.qr(A)
        s = s - k @ (k.T @ s) if on.sum() > 3 * A.shape[1] else s - A[:, :2] @ np.linalg.lstsq(A[:, :2], s, rcond=None)[0]
        s = np.where(np.sign(s) == np.sign(e[on]), s, 0)                                    # never against its own prediction
        w = s / v[on]
        w /= max(np.abs(w).sum(), 1e-9)
        out[t, j[on]] = np.clip(w, -cap, cap)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("part", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("equity", 1e5), ("edges", "3,6,10,15,20"), ("rules", ",".join(RULES))):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q, rows = Auctions(a.auctions, p), Neutral(p), []
    for what in ("day", "night"):
        files = sorted(glob.glob(os.path.join(a.preds, "**", f"pred-{what}-*.npz"), recursive=True))
        pred = np.mean([np.load(f)["pred"][:len(p.days)].astype(np.float32) for f in files], 0)
        on = np.flatnonzero(np.isfinite(pred).any(1) & (p.days >= (a.first or "0")))
        k = on[on < len(p.days) - 2]
        for rule, edge in itertools.product(a.rules.split(","), map(float, a.edges.split(","))):
            w = weights(pred, q, p, edge, rule=rule)
            w = np.where(au.fills[what], w, 0)
            one = w * au.paid[what]
            gross, short = np.abs(w).sum(1), np.maximum(-w, 0).sum(1) * S.BORROW * (what == "night")
            r = {"what": what, "rule": rule, "edge": edge, "net": round(float(w[k].sum(1).mean()), 3), "no_closing_auction": int((au.no_close[1:] & (w[:-1] != 0)).sum()), "models": len(files), "names_a_day": round(float((w[k] != 0).sum(1).mean()), 1), "gross": round(float(gross[k].mean()), 2), "bps_of_traded": round(float(1e4 * one[k].sum() / (gross[k].sum() + 1e-9)), 2)}
            # the price our own order moves: a tenth of the day's volatility times the root of our share of the auction, on top of 1 bp
            a1, a2 = (au.vo, au.vc) if what == "day" else (au.vc, au.vo)
            sig = np.nan_to_num(np.clip(G.rstd(p.ret, 63), .005, .3), nan=.05)
            nxt = lambda x, n: np.vstack([x[n:], np.full((n, x.shape[1]), np.nan, np.float32)])                # noqa: E731
            size = np.abs(w) * a.equity
            push = sum(1e-4 + 0.1 * sig * np.sqrt(size / np.maximum(np.nan_to_num(nxt(v, n), nan=1e4), 1e4)) for v, n in ((a1, 1), (a2, 1 if what == "day" else 2)))
            real = (np.abs(w) * push).sum(1) + gross * S.SEC + short
            for times in (1, 2):
                r[f"real_{times}"] = told((one.sum(1) - times * real)[k], p.days[k])
            r["real_bps_a_side"] = round(float(1e4 * (np.abs(w) * push).sum() / 2 / gross.sum()), 2) if gross.sum() else None
            won = np.sort((one - np.abs(w) * push)[k][(w[k] < 0) & (one[k] > 0)])
            total, lost = float((one.sum(1) - real)[k].sum()), {}
            for part in (.03, .1):                                                              # the best shorts turn out to be the ones nobody lends
                lost[str(part)] = round(1 - float(won[len(won) - int(part * (w[k] < 0).sum()):].sum()) / (total + 1e-12), 2) if total > 0 else None
            r["left_without_best_shorts"] = lost
            for bps in (0, 1, 2, 3):
                r[f"at_{bps}"] = told((one.sum(1) - gross * (2 * bps * 1e-4 + S.SEC * (bps > 0)) - short * (bps > 0))[k], p.days[k])
            trades = np.sort(one[k][w[k] != 0])
            r["without_best_1pct_trades_bps_of_traded"] = round(float(1e4 * trades[:-max(1, len(trades) // 100)].sum() / (gross[k].sum() + 1e-9)), 2)
            for side, m in (("long", w > 0), ("short", w < 0), ("rank<300", (w != 0) & (p.place < 300)), ("rank300-1000", (w != 0) & (p.place >= 300))):
                r[side + "_bps_of_traded"] = round(float(1e4 * one[k][m[k]].sum() / (np.abs(w[k])[m[k]].sum() + 1e-9)), 2)
            v = au.vo if what == "day" else au.vc
            share = np.abs(w[:-1]) * 1e5 / np.maximum(v[1:], 1)
            r["share_of_auction_p50_p99"] = [round(float(x), 5) for x in np.nanquantile(share[k[:-1]][w[k[:-1]] != 0], [.5, .99])] if (w[k] != 0).any() else None
            v = G.rstd(p.ret, 63)
            r["by_volatility"] = {f"{x}-{y}": [round(float(1e4 * one[k][m].sum() / (np.abs(w[k])[m].sum() + 1e-9)), 1), int(m.sum())] for x, y in ((0, 2), (2, 3), (3, 4.5), (4.5, 7), (7, 99)) for m in [(w[k] != 0) & (v[k] >= x / 100) & (v[k] < y / 100)]}
            rows.append(r)
            print(json.dumps(r), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump(rows, open(os.path.join(a.out, "book.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
