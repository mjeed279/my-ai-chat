"""Does one fund's past say what another fund does next? Every fund as leader and as follower, at once (stocks, sectors, bonds, credit,
gold, oil, world, volatility). Signals of the close of t; traded from the next opening: that day, the night after it, or five days.

    python -m discovery.leaders --panel P --part 0/1 --last 2021-12-31 --out out

Position = signal in standard units (past year only), as it is or only when it is over 1, always or only in calm / wild / rising /
falling markets. Followers raw and with their market part hedged with SPY. Net: half a cent or 0.5 bp a side (the dearer), the hedge pays
too; then doubled."""
import argparse
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G


def table(p, j):
    r, n, d, c, v = (x[:, j].astype(np.float64) for x in (p.ret, p.night, p.day, p.c, p.v))
    out = {}
    for w in (1, 2, 3, 5, 10, 21, 63, 126, 252):
        out[f"mom{w}"] = G.rsum(r, w)
        if w <= 63:
            out[f"night{w}"], out[f"day{w}"] = G.rsum(n, w), G.rsum(d, w)
    for w in (5, 20, 60):
        out[f"vol{w}"], out[f"volume{w}"] = np.log(G.rstd(r, w) + 1e-9) - np.log(G.rstd(r, 250) + 1e-9), G.rmean(v, w) / G.rmean(v, 250)
        out[f"place{w}"] = c / G.rmax(p.h[:, j].astype(np.float64), w) - 1
    up, dn = G.rmean(np.maximum(r, 0), 2), G.rmean(np.maximum(-r, 0), 2)
    out["rsi2"], out["inbar"] = up / (up + dn + 1e-9), (c - p.l[:, j]) / (p.h[:, j] - p.l[:, j] + 1e-9)
    return out


def standard(x, w=250):
    z = (x - G.rmean(x, w)) / (G.rstd(x, w) + 1e-9)
    return np.clip(np.nan_to_num(z), -3, 3).astype(np.float32)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", "0/1"), ("last", "2021-12-31"), ("out", "out"), ("start", 510)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    T = len(p.days)
    e = np.flatnonzero(p.etf & (np.isfinite(p.c).mean(0) > .97))
    names = [str(p.names[j]) for j in e]
    spy = names.index("SPY")
    f = lambda x, k: np.vstack([x[k:], np.full((k, x.shape[1]), np.nan, x.dtype)])                     # noqa: E731
    o, c = p.o[:, e].astype(np.float64), p.c[:, e].astype(np.float64)
    vol, beta = G.rstd(p.ret[:, e], 63), np.clip(np.nan_to_num(p.beta(126)[:, e], nan=1), -4, 4)
    beta = np.nan_to_num(G.rcorr(p.ret[:, e], np.repeat(p.ret[:, e[spy]:e[spy] + 1], len(e), 1), 126) * G.rstd(p.ret[:, e], 126) / G.rstd(p.ret[:, e[spy]:e[spy] + 1], 126))
    move = {"day": f(c, 1) / f(o, 1) - 1, "night": f(o, 2) / f(c, 1) - 1, "five": f(o, 6) / f(o, 1) - 1}
    side = np.nan_to_num(np.maximum(0.005 / p.raw[:, e], 0.5e-4), nan=1e-3)
    Y, cost, what = [], [], []
    for h, m in move.items():
        m = np.nan_to_num(m)
        scale = 0.01 / np.maximum(np.nan_to_num(vol, nan=1), .002)
        Y += [m * scale, (m - beta * m[:, spy:spy + 1]) * scale]
        cost += [2 * side * scale, 2 * (side + np.abs(beta) * side[:, spy:spy + 1]) * scale]
        what += [(n, h, x) for x in ("raw", "hedged") for n in names]
    Y, cost, days = np.hstack(Y)[a.start:T - 7], np.hstack(cost)[a.start:T - 7], p.days[a.start:T - 7]
    m21, wild = G.rsum(p.ret[:, e[spy]:e[spy] + 1], 200)[:, 0], (G.rstd(p.ret[:, e[spy]:e[spy] + 1], 20) > G.rstd(p.ret[:, e[spy]:e[spy] + 1], 250))[:, 0]
    when = {"always": np.ones(T, bool), "rising": m21 > 0, "falling": m21 <= 0, "wild": wild, "calm": ~wild}
    n, half, rows, series, tests, high = len(Y), len(Y) // 2, [], [], 0, np.zeros(8, int)
    ym, five = Y - Y.mean(0), np.array([k[1] == "five" for k in what])
    for name, x in table(p, e).items():
        z = standard(x)
        for shape, s in (("linear", z), ("over1", np.where(np.abs(z) > 1, np.sign(z), 0))):
            for w, on in when.items():
                X = (s * on[:, None])[a.start:T - 7].astype(np.float64)
                X = X - 0                                                                # the mean position is told, not removed: see t_timing
                Xc = X - X.mean(0)
                g = Xc.T @ ym / n                                                        # timing alone, without the drift of the follower
                t = g / (np.sqrt(np.maximum((Xc ** 2).T @ (ym ** 2) / n - g ** 2, 1e-12) / n))
                t[:, five] /= 5 ** .5                                                     # five days that overlap count once
                t[(X != 0).mean(0) < .05] = 0
                tests += t.size
                high += [(np.abs(t) > k).sum() for k in range(8)]
                for i, k in np.argwhere(np.abs(t) > 3.7):
                    sign = np.sign((X[:half, i] * Y[:half, k]).sum())
                    gross, fee = np.sign(t[i, k]) * X[:, i] * Y[:, k], np.abs(X[:, i]) * cost[:, k]
                    if what[k][1] == "five":
                        fee = fee / 5 * 2
                        gross = gross / 5
                    net = gross - fee
                    lags = 10 if what[k][1] == "five" else 5
                    rows.append({"leader": names[i], "signal": name, "shape": shape, "when": w, "follower": what[k][0], "hold": what[k][1], "kind": what[k][2], "sign": int(np.sign(t[i, k])), "t_timing": round(float(abs(t[i, k])), 2),
                                 "t_net": round(S.tstat(net, lags), 2), "t_net2": round(S.tstat(net - fee, lags), 2), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2), "bps_of_traded": round(float(1e4 * net.sum() / (np.abs(X[:, i]).sum() + 1e-9)), 2),
                                 "t_second_half": round(S.tstat(sign * X[half:, i] * Y[half:, k] - fee[half:], lags), 2), "without_best5": round(S.tstat(np.sort(net)[:-5], 0), 2), "days_in": round(float((X[:, i] != 0).mean()), 2)})
                    series.append(net.astype(np.float32))
    os.makedirs(a.out, exist_ok=True)
    order = np.argsort([-r["t_net2"] for r in rows])[:3000]
    rows, series = [rows[i] for i in order], [series[i] for i in order]
    np.savez_compressed(os.path.join(a.out, "leaders.npz"), days=days, net=np.stack(series) if series else np.zeros((0, 1)))
    json.dump({"tests": tests, "over": high.tolist(), "rows": rows}, open(os.path.join(a.out, "leaders.json"), "w"))
    from math import erfc
    print(f"{len(names)} funds, {n} days, {tests} tests; |t| over 0..7: {high.tolist()}; by luck: {[round(tests * erfc(k / 2 ** .5)) for k in range(8)]}")
    for r in rows[:40]:
        print(json.dumps(r))


if __name__ == "__main__":
    main()
