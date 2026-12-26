"""Which of the shares we would sell short does the broker lend today? The list has no past, so it is learned from what is known of a share.
    python -m discovery.borrow --panel P --out out"""
import argparse
import json
import os
import urllib.request

import numpy as np

from discovery import signals as G


def facts(p, t):
    """What may tell an easy borrow from a hard one, for all shares at the evening t."""
    r21 = np.nan_to_num(G.rsum(p.ret[t - 30:t + 1], 21)[-1])
    vol = np.nan_to_num(G.rstd(p.ret[t - 70:t + 1], 63)[-1], nan=.1)
    age = np.isfinite(p.c[max(0, t - 500):t + 1]).sum(0)
    v5 = np.nan_to_num(np.log((G.rmean(p.v[t - 30:t + 1], 5)[-1] + 1) / (p.adv[t] + 1)))
    turn = np.log(p.raw[t] + 1e-9)
    return np.column_stack([np.log(vol), np.log(vol) ** 2, turn, np.log(np.nan_to_num(p.adv[t]) + 1), r21, np.maximum(r21, 0), np.minimum(age / 500, 1), age < 120, v5])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    q = urllib.request.Request("https://paper-api.alpaca.markets/v2/assets?status=active&asset_class=us_equity", headers={"APCA-API-KEY-ID": os.environ["ALPACA_PAPER_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["ALPACA_PAPER_SECRET"]})
    with urllib.request.urlopen(q, timeout=120) as r:
        assets = {x["symbol"]: x for x in json.load(r)}
    p = G.Panel(a.panel)
    t = len(p.days) - 1
    j = np.flatnonzero(p.universe[t] & np.isfinite(p.c[t]))
    j = np.array([k for k in j if str(p.names[k]) in assets])
    easy = np.array([bool(assets[str(p.names[k])]["easy_to_borrow"]) for k in j])
    shortable = np.array([bool(assets[str(p.names[k])]["shortable"]) for k in j])
    x = facts(p, t)[j]
    print(f"{p.days[t]}: {len(j)} shares, easy to borrow {easy.mean():.3f}, shortable {shortable.mean():.3f}")
    vol, r21, price, age = np.exp(x[:, 0]) * 100, x[:, 4], np.exp(x[:, 2]), x[:, 6] * 500
    for name, v, cuts in (("volatility %", vol, (0, 2, 3, 4.5, 7, 99)), ("21-day return", r21, (-9, -.3, -.1, .1, .3, .6, 9)), ("price", price, (0, 10, 20, 50, 1e9)), ("rank", p.place[t][j], (0, 100, 300, 600, 1000)), ("sessions listed", age, (0, 120, 250, 499, 501))):
        print(name, {f"{lo}-{hi}": (round(float(easy[m].mean()), 3), int(m.sum())) for lo, hi in zip(cuts, cuts[1:]) for m in [(v >= lo) & (v < hi)] if m.any()})
    mean, std = x.mean(0), x.std(0) + 1e-9
    z, w = np.column_stack([np.ones(len(x)), (x - mean) / std]), np.zeros(x.shape[1] + 1)
    for _ in range(50):                                                                    # logistic regression, a little ridge
        f = 1 / (1 + np.exp(-z @ w))
        H = (z * (f * (1 - f))[:, None]).T @ z + np.eye(len(w))
        w += np.linalg.solve(H, z.T @ (easy - f) - w)
    f, order = 1 / (1 + np.exp(-z @ w)), None
    order = np.argsort(f)
    hard = ~easy
    auc = (np.argsort(np.argsort(-f))[hard].sum() - hard.sum() * (hard.sum() - 1) / 2) / max(1, hard.sum() * easy.sum())
    print(f"told apart {1 - auc:.3f} (area under the curve); of the 20 % least easy {hard[order[:len(j) // 5]].mean():.3f} are hard; the rest {hard[order[len(j) // 5:]].mean():.3f}")
    print("hard ones:", [str(p.names[k]) for k in j[hard]][:80])
    os.makedirs(a.out, exist_ok=True)
    json.dump({"day": str(p.days[t]), "mean": mean.tolist(), "std": std.tolist(), "w": w.tolist(), "base": float(easy.mean())}, open(os.path.join(a.out, "borrow.json"), "w"))
    print(json.dumps({"mean": mean.round(4).tolist(), "std": std.round(4).tolist(), "w": w.round(4).tolist()}))


if __name__ == "__main__":
    main()
