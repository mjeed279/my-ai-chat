"""Count the day book again, share by share, dollar by dollar, with nothing shared with ``joint.account`` but the weights and the files.

    python -m discovery.recount --panel P --auctions A --preds DIR --first 2022-01-01 --last 2023-12-31 --out out

Runs ``stress`` first (it writes the weights), then for every share of every day: whole shares from the raw price of 09:12 (of the evening if there was none), the raw
opening auction, the raw closing auction (the last price of the tape if there was none), fees by the letter."""
import argparse
import json
import os

import numpy as np

from discovery import stress


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("pre", "data/pre.npz")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    stress.main(argv)
    z, x, s = np.load(a.panel, allow_pickle=False), np.load(a.auctions), np.load(os.path.join(a.out, "stress.npz"))
    days, at = list(z["days"]), {d: i for i, d in enumerate(z["days"])}
    raw, close, factor, ao, ac, vo, vc, tape_o = z["raw"], z["c"], z["c"] / z["raw"], x["ao"], x["ac"], x["vo"], x["vc"], z["o"]
    early = np.load(a.pre)["p912"]
    mine, trades, worst = [], 0, []
    gaps = []
    for d, w, theirs in zip(s["days"], s["wish"], s["gains"]):
        t, cash = at[d], 0.0
        for j in np.flatnonzero(w):
            f = float(factor[t + 1, j])
            if not np.isfinite(f) or not np.isfinite(ao[t + 1, j]):                         # not traded, or no opening auction: no order was filled
                continue
            m = early[t + 1, j] if t + 1 < len(early) else np.nan
            shares = round(float(w[j]) * 1e5 / max(float(m) if np.isfinite(m) and m > 0 else float(raw[t, j]) * float(factor[t, j]) / f, 1.0))
            buy, sell = float(ao[t + 1, j]) / f, float(ac[t + 1, j]) / f
            if not np.isfinite(buy) or abs(ao[t + 1, j] / tape_o[t + 1, j] - 1) >= .2:
                continue
            if not np.isfinite(sell) or abs(ac[t + 1, j] / close[t + 1, j] - 1) >= .2:
                sell = float(raw[t + 1, j])
            notional = abs(shares) * buy
            r = np.diff(np.log(close[t - 63:t + 1, j].astype(float)))
            sigma = float(np.clip(np.nanstd(r), .005, .3)) if np.isfinite(r).sum() > 40 else .05
            push = sum(1e-4 + .1 * sigma * (notional / max(float(v) if np.isfinite(v) else 1e4, 1e4)) ** .5 for v in (vo[t + 1, j], vc[t + 1, j]))
            fees = notional * 0.21e-4 + abs(shares) * 0.000166
            gain = shares * (sell - buy) - notional * push - fees
            cash += gain
            gaps.append((abs(shares * (sell - buy) - 1e5 * float(theirs[j])), str(z["names"][j]), str(days[t + 1]), shares, buy, sell, float(w[j]) * 1e5, 1e5 * float(theirs[j]), float(factor[t, j]), f))
            trades += 1
            worst.append((gain, str(z["names"][j]), str(days[t + 1]), shares, round(buy, 2), round(sell, 2)))
        mine.append(cash / 1e5)
    mine, told = np.array(mine), s["net"].astype(float)
    print(json.dumps({"recount": {"days": len(mine), "trades": trades, "mean_bps": round(1e4 * mine.mean(), 3), "told_bps": round(1e4 * told.mean(), 3), "correlation": round(float(np.corrcoef(mine, told)[0, 1]), 5), "largest_gap_bps": round(float(1e4 * np.abs(mine - told).max()), 2)}}))
    gaps.sort(reverse=True)
    for x in gaps[:12]:
        print("gap", x)
    worst.sort()
    print(json.dumps({"worst": worst[:8], "best": worst[-8:]}))


if __name__ == "__main__":
    main()
