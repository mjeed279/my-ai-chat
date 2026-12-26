"""One account, day and night: the same money works from the opening to the closing auction and from there to the next opening.
What both books want is not sold and bought again, and only the difference pays.

    python -m discovery.joint --panel P --auctions A --preds DIR --last 2021-12-31 --out out

Costs a side: 1 bp + a tenth of the volatility times the root of our share of the auction (100,000 dollars), SEC and FINRA fees, 3 % a year for
nights short. Told once and with the costs doubled."""
import argparse
import glob
import itertools
import json
import os

import numpy as np

from discovery import book as B
from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions
from discovery.risk import Neutral


def read(folder, what, n):
    files = sorted(glob.glob(os.path.join(folder, "**", f"pred-{what}-*.npz"), recursive=True))
    return np.mean([np.load(f)["pred"][:n].astype(np.float32) for f in files], 0), len(files)


def best(e, v, A, fixed, k, risk, up, down, cap, price=None, tries=500, small=1e-9):
    """The w that maximises  sum(e w - fixed |w| - k |w|^1.5 - risk w^2 / 2)  with  A'(w v) = 0,  0 <= w <= cap where ``up``, -cap <= w <= 0 where ``down``.
    The gain is strictly concave, so there is one such w. Its prices of the common bets are the lowest point of a convex function:
    Newton steps, each made shorter until that function falls. Not found: an error, never a book that is half ready."""
    def book(price):
        f = e - v * (A @ price)
        m = np.maximum(np.abs(f) - fixed, 0)
        r = (-1.5 * k + np.sqrt(2.25 * k * k + 4 * risk * m)) / (2 * risk)                          # m = 1.5 k sqrt(w) + risk w
        r = np.where((f > 0) & ~up | (f < 0) & ~down, 0, np.minimum(r, np.sqrt(cap)))
        size = r * r
        return np.sign(f) * size, r, float((np.abs(f) * size - fixed * size - k * size * r - risk * size * size / 2).sum())
    price = np.zeros(A.shape[1]) if price is None else np.asarray(price, np.float64)
    w, r, high = book(price)
    for _ in range(tries):
        left = A.T @ (w * v)
        if np.abs(left).max() < small:
            return w
        slope = np.where((r > 0) & (r < np.sqrt(cap)), 1 / (risk + .75 * k / np.maximum(r, 1e-9)), 0)
        H = (A * (slope * v * v)[:, None]).T @ A
        step = np.linalg.solve(H + np.eye(len(H)) * (np.trace(H) / len(H) * 1e-6 + 1e-9), left)
        size, gain = 1.0, float(left @ step)
        while size > 1e-12:
            w1, r1, high1 = book(price + size * step)
            if high1 <= high - 1e-4 * size * gain or np.abs(A.T @ (w1 * v)).max() < np.abs(left).max() * (1 - 1e-4 * size) and high1 <= high + 1e-15:
                break
            size /= 2
        else:
            raise RuntimeError(f"no best book: {np.abs(left).max()} of the common bets is left")
        price, w, r, high = price + size * step, w1, r1, high1
    raise RuntimeError(f"no best book after {tries} steps: {np.abs(A.T @ (w * v)).max()} of the common bets is left")


def chosen(pred, q, p, au, what, gamma, times=1.0, rule="no_ssr", cap=0.02, equity=1e5, start=None):
    """The book that is best after its own costs: expected move less fees, less the push of the order (known from the last 21 auctions),
    less risk; nothing left of the common bets; gross at most 1. The one best book is searched until it is found (``best``), from any start."""
    buy, sell = B.allowed(p, rule)
    usual = [G.rmean(x, 21) for x in ((au.vo, au.vc) if what == "day" else (au.vc, au.vo))]
    out = np.zeros(pred.shape, np.float32)
    for t in np.flatnonzero(np.isfinite(pred).any(1)):
        n = q.ok[t]
        j, v, A = q.idx[t, n], q.vol[t, n].astype(np.float64), q.Q[t, n].astype(np.float64)
        e = np.nan_to_num(pred[t, j]).astype(np.float64) * 3 * v
        fixed = times * (2e-4 + S.SEC)
        k = times * 0.1 * v * sum(np.sqrt(equity / np.maximum(np.nan_to_num(x[t, j], nan=1e5), 1e5)) for x in usual)
        w = best(e, v, A, fixed, k, gamma * v * v, buy[t, j], sell[t, j], cap, None if start is None else start(t, A.shape[1]))
        out[t, j] = w / max(1.0, np.abs(w).sum())
    return out


def morning_price(p, path):
    """Row t: the price of t+1 at 09:12 (in the prices of the panel), else the close of t: what the number of shares is counted from."""
    z, n = np.load(path), len(p.days)
    now = np.vstack([z["p912"][:n], np.full((max(0, n - len(z["days"])), len(p.names)), np.nan, np.float32)]) * p.c / p.raw
    now = np.vstack([now[1:], np.full((1, now.shape[1]), np.nan, np.float32)])
    return np.where(np.isfinite(now) & (now > 0), now, p.c)


def real_orders(p, au, wd, wn, equity=1e5, seen=None):
    """Whole shares, and no order that crosses from long to short: the broker takes a sale of what is held or a new short, not both at once.
    A name that should turn is only closed in that auction. Rows as in ``account``; the number of shares comes from the prices of the evening,
    or from ``seen`` (``morning_price``): then the day's weight is what those shares cost at the opening they really got."""
    wd, wn, price = np.where(au.fills["day"], wd, 0), np.where(au.fills["night"], wn, 0), np.maximum(p.raw, 1)
    one, held, turned = price / equity, np.zeros(wd.shape[1], np.float32), 0
    d, n = np.zeros_like(wd), np.zeros_like(wn)
    for t in range(len(wd)):
        x = np.nan_to_num(np.round(wd[t] / one[t]) * one[t])
        cross = x * held < 0
        turned += int(cross.sum())
        d[t] = np.where(cross, 0, x)
        x = np.nan_to_num(np.round(wn[t] / one[t]) * one[t])
        cross = x * d[t] < 0
        turned += int(cross.sum())
        n[t] = held = np.where(cross, 0, x)
    if seen is not None:
        opened = np.vstack([au.ao[1:], np.full((1, d.shape[1]), np.nan, np.float32)])
        tick = np.maximum(seen * p.raw / p.c, 1) / equity                               # one share at the price that was seen
        d = np.nan_to_num(np.where(d == 0, 0, np.round(np.where(np.isfinite(wd), wd, 0) / tick) * tick)) * np.nan_to_num(opened / seen, nan=1)
    return d, n, turned


def account(p, au, wd, wn, equity=1e5):
    """Rows t: day of t+1, then the night after it. Returns gross, costs once, of each row; all in parts of the equity."""
    nxt = lambda x, n: np.vstack([x[n:], np.full((n, x.shape[1]), np.nan, np.float32)])                      # noqa: E731
    wd, wn = np.where(au.fills["day"], wd, 0), np.where(au.fills["night"], wn, 0)
    sig = np.nan_to_num(np.clip(G.rstd(p.ret, 63), .005, .3), nan=.05)
    before = np.vstack([np.zeros((1, wn.shape[1]), np.float32), wn[:-1]])                                  # held through the night into this opening
    cost, sold = 0, 0
    for change, volume in ((wd - before, nxt(au.vo, 1)), (wn - wd, nxt(au.vc, 1))):
        d = np.abs(change)
        cost = cost + (d * (1e-4 + 0.1 * sig * np.sqrt(d * equity / np.maximum(np.nan_to_num(volume, nan=1e4), 1e4)))).sum(1)
        sold = sold + np.maximum(-change, 0).sum(1)
    gross = (wd * au.paid["day"]).sum(1) + (wn * au.paid["night"]).sum(1)
    return gross, cost + sold * S.SEC + sold * 0.000166 / 20 + np.maximum(-wn, 0).sum(1) * S.BORROW, np.abs(wd - before).sum(1) + np.abs(wn - wd).sum(1)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("day", "6,8,10,15"), ("night", "4,6,8,10"), ("rules", "no_ssr,calm_shorts"), ("gammas", ""), ("caps", "0.02"), ("only", ""), ("times", "1,2")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q, rows, series = Auctions(a.auctions, p), Neutral(p), [], []
    (pd, nd), (pn, nn) = read(a.preds, "day", len(p.days)), read(a.preds, "night", len(p.days)) if a.only != "day" else (None, 0)
    pn = pd if pn is None else pn
    on = np.flatnonzero(np.isfinite(pd).any(1) & np.isfinite(pn).any(1) & (p.days >= (a.first or "0")))
    k = on[on < len(p.days) - 2]
    for rule in a.rules.split(","):
        if a.gammas:
            break
        day = {e: B.weights(pd, q, p, float(e), rule=rule) for e in a.day.split(",")} | {"0": np.zeros_like(p.ret)}
        night = {e: B.weights(pn, q, p, float(e), rule=rule) for e in a.night.split(",")} | {"0": np.zeros_like(p.ret)}
        for ed, en in itertools.product(day, night):
            if ed == en == "0":
                continue
            g, c, turn = account(p, au, day[ed], night[en])
            r = {"rule": rule, "edge_day": float(ed), "edge_night": float(en), "models": [nd, nn], "turnover": round(float(turn[k].mean()), 2), "gross_day": round(float(np.abs(day[ed][k]).sum(1).mean()), 2), "gross_night": round(float(np.abs(night[en][k]).sum(1).mean()), 2),
                 "names_day": round(float((day[ed][k] != 0).sum(1).mean()), 1), "names_night": round(float((night[en][k] != 0).sum(1).mean()), 1), "before": B.told(g[k], p.days[k]), "real": B.told((g - c)[k], p.days[k]), "double": B.told((g - 2 * c)[k], p.days[k])}
            rows.append(r)
            series.append((g - c)[k].astype(np.float32))
            print(json.dumps(r), flush=True)
    zero = np.zeros_like(p.ret)
    for rule, times, gamma, cap in itertools.product(a.rules.split(","), a.times.split(",") if a.gammas else (), a.gammas.split(","), a.caps.split(",")):
        wd, wn = (chosen(x, q, p, au, what, float(gamma), float(times), rule, float(cap)) if a.only in ("", what) else zero for x, what in ((pd, "day"), (pn, "night")))
        for name, d, n in (("both", wd, wn), ("day", wd, zero), ("night", zero, wn)):
            if a.only and name != a.only:
                continue
            d, n, turned = real_orders(p, au, d, n)
            g, c, turn = account(p, au, d, n)
            r = {"rule": f"{rule}*{times}g{gamma}c{cap} {name}", "turned": turned, "edge_day": 0.0, "edge_night": 0.0, "models": [nd, nn], "turnover": round(float(turn[k].mean()), 2), "gross_day": round(float(np.abs(d[k]).sum(1).mean()), 2), "gross_night": round(float(np.abs(n[k]).sum(1).mean()), 2),
                 "names_day": round(float((np.abs(d[k]) > 1e-4).sum(1).mean()), 1), "names_night": round(float((np.abs(n[k]) > 1e-4).sum(1).mean()), 1), "left_common": round(float(np.mean([np.linalg.norm(q.Q[t, q.ok[t]].T @ (d[t, q.idx[t, q.ok[t]]] * q.vol[t, q.ok[t]])) / (np.linalg.norm(d[t, q.idx[t, q.ok[t]]] * q.vol[t, q.ok[t]]) + 1e-9) for t in k[::20]])), 3),
                 "before": B.told(g[k], p.days[k]), "real": B.told((g - c)[k], p.days[k]), "double": B.told((g - 2 * c)[k], p.days[k])}
            rows.append(r)
            series.append((g - c)[k].astype(np.float32))
            print(json.dumps(r), flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "joint.npz"), days=p.days[k], net=np.stack(series))
    json.dump(rows, open(os.path.join(a.out, "joint.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
