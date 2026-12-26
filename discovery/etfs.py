"""Funds against their own past, not against each other: does the day go on, turn, or follow the clock, in 60 ETFs at once?

Every rule holds one unit of risk in each fund (yesterday's 20-day volatility), long or short by the sign of its signal, or only
when the signal is large. Net of half the spread twice: one cent or 0.5 bps, whichever is dearer, and doubled.
    python -m discovery.etfs --panel P --half H --part 0/4 --last 2021-12-31 --out out"""
import argparse
import itertools
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.intraday import Half

GROUPS = {"index": "SPY QQQ IWM DIA MDY".split(), "sector": "XLE XLF XLK XLV XLI XLY XLP XLU XLB XLRE XLC SMH XBI KRE XOP XHB XRT ITB IYR".split(),
          "bond_gold": "TLT IEF LQD HYG JNK AGG BND TIP GLD SLV GDX GDXJ USO UNG".split(), "world": "EFA EEM FXI EWZ EWJ EWG EWU INDA MCHI".split(),
          "levered": "TQQQ SQQQ SPXL SPXS SOXL SOXS UPRO SPXU TNA TZA".split(), "vol": "VXX UVXY SVXY".split()}


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("half", "data/half.npz"), ("part", "0/1"), ("last", "2021-12-31"), ("out", "out")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i, n = map(int, a.part.split("/"))
    h = Half(a.panel, a.half, a.last)
    names = np.array([str(x) for x in np.load(a.half)["names"]])
    p, start, rows, series = h.p, 260, [], []
    day = {k: getattr(p, k)[:, h.cols] for k in ("ret", "night", "day", "raw")}
    vol, vday, vnight = (G.lag(G.rstd(day[k], 20), 1) for k in ("ret", "day", "night"))
    cents = G.lag(np.maximum(0.005 / day["raw"], 0.5e-4), 1)                              # one side: half a cent, at least half a basis point
    years = np.array([d[:4] for d in h.days[start:-2]])
    trend = {w: G.lag(np.sign(G.rsum(day["ret"], w)), 1) for w in (5, 20, 60, 200)}
    plan = list(itertools.product(GROUPS, (0, 1, 2, 4, 6, 9, 11), ("sofar", "since_close", "last", "first", "night", "vwap", "same_20", "yesterday"), (0.0, 0.5, 1.0, 1.5), ("+1", "close", "next"), ("", "trend20", "trend200", "calm", "wild")))[i::n]
    wild = vol > G.lag(G.rmean(vol, 250), 1)
    for group, k, f, big, x, when in plan:
        if x == "+1" and k == 11 or f == "first" and k == 0:
            continue
        g = np.flatnonzero(np.isin(names, GROUPS[group]))
        with np.errstate(all="ignore"):
            s = (day["ret"] if f == "yesterday" else h.feature(f, k))
            s = (G.lag(s, 1) if f == "yesterday" else s)[:, g] / (vol[:, g] * (((k + 1) / 13) ** .5 if f in ("sofar", "vwap") else 0.28 if f in ("last", "first", "same_20") else 1))
            side = np.where(np.abs(s) >= big, np.sign(s), 0)
            if when.startswith("trend"):
                side = np.where(side == trend[int(when[5:])][:, g], side, 0)
            elif when:
                side = np.where(wild[:, g] == (when == "wild"), side, 0)
            entry = h.o[:, k + 1][:, g]
            out = (h.c[:, k + 1] if x == "+1" else h.c[:, 12] * (h.next_open if x == "next" else 1))[:, g]
            move = np.nan_to_num(out / entry - 1)
            w = np.nan_to_num(side * 0.01 / vol[:, g])
            w = np.where(np.isfinite(entry), np.clip(w, -2, 2), 0) / max(1, len(g))
        gross, fee = (w * move).sum(1)[start:-2], (2 * np.abs(w) * np.nan_to_num(cents[:, g])).sum(1)[start:-2]
        if (np.abs(w).sum(1)[start:-2] > 0).mean() < .05:
            continue
        t = S.tstat(gross)
        net = np.sign(t) * gross - fee
        r = {"name": f"{group}|{f}|{when}", "after": k, "big": big, "exit": x, "sign": int(np.sign(t)), "t_gross": round(abs(t), 2), "t_net": round(S.tstat(net), 2), "t_net2": round(S.tstat(net - fee), 2),
             "bps_of_traded": round(float(1e4 * net.sum() / (np.abs(w).sum(1)[start:-2].sum() + 1e-9)), 2), "net_bps": round(float(1e4 * net.mean()), 3), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2),
             "years_up": int(sum(net[years == y].mean() > 0 for y in sorted(set(years)))), "years": len(set(years))}
        rows.append(r)
        series.append(net.astype(np.float32) if r["t_net"] > 1.5 else None)
    os.makedirs(a.out, exist_ok=True)
    keep = [j for j, s in enumerate(series) if s is not None]
    np.savez_compressed(os.path.join(a.out, f"etfs-{i}.npz"), days=h.days[start:-2], index=np.array(keep), net=np.stack([series[j] for j in keep]) if keep else np.zeros((0, 1)))
    with open(os.path.join(a.out, f"etfs-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    print(len(rows), "rules")


if __name__ == "__main__":
    main()
