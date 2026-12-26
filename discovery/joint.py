"""One account, day and night: the same money works from the opening to the closing auction and from there to the next opening.
What both books want is not sold and bought again, and only the difference pays.

    python -m discovery.joint --panel P --auctions A --preds DIR --last 2021-12-31 --out out

Costs a side: 1 bp + a tenth of the volatility times the root of our share of the auction (100,000 dollars), SEC fee, 3 % a year for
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
    return gross, cost + sold * S.SEC + np.maximum(-wn, 0).sum(1) * S.BORROW, np.abs(wd - before).sum(1) + np.abs(wn - wd).sum(1)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("day", "6,8,10,15"), ("night", "4,6,8,10"), ("rules", "no_ssr,calm_shorts")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q, rows, series = Auctions(a.auctions, p), Neutral(p), [], []
    (pd, nd), (pn, nn) = read(a.preds, "day", len(p.days)), read(a.preds, "night", len(p.days))
    on = np.flatnonzero(np.isfinite(pd).any(1) & np.isfinite(pn).any(1) & (p.days >= (a.first or "0")))
    k = on[on < len(p.days) - 2]
    for rule in a.rules.split(","):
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
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "joint.npz"), days=p.days[k], net=np.stack(series))
    json.dump(rows, open(os.path.join(a.out, "joint.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
