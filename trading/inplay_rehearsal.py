"""Rehearsal of the stocks-in-play study on invented prices: no market data, no network.

Every world is a complete small study: tapes, arrival delays, halts, ``decide``, ``simulate``,
models trained on the first sessions, the 16 tests and Holm on the rest. Prices are martingales
with heavy tails, a common shock, changing volatility and volume that follows volatility.

- ``null``: nothing can be predicted. Costs are added back, so the average trade is worth zero:
  the hardest case for the strategy tests, and a test of the engine itself, because any look
  into the future would show up as a gross profit.
- ``costs``: the same worlds with costs, as they would be judged.
- ``skill``: the drift after the entry window follows the opening candle's strength. The study must find it.

    python -m trading.inplay_rehearsal --worlds 200 --out rehearsal.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from multiprocessing import Pool

import numpy as np

from . import inplay as I

FEES = I.Fees([("2000-01-01", 27.8)], [("2000-01-01", 0.000166)], "2099-12-31")
DAY = "2026-01-05"


def session(rng, stocks: int, vol: float, skill: float = 0.0, points: int = 420):
    """{name: (full SIP tape, IEX part, atr, usual opening volumes, halts, next session's tape)}"""
    common = rng.standard_t(4, points) * .5
    out = {}
    # dense in the opening window, sparser after it, as real tapes are
    for i in range(stocks):
        t = np.sort(np.r_[rng.uniform(0, 300, 60), 300 + 23100 * rng.beta(.8, 1, points - 60)])
        own = vol * math.exp(rng.normal(0, .4))
        dt = np.diff(t, prepend=0)
        step = own * .02 * np.sqrt(dt / I.CLOSE) * (rng.standard_t(4, points) + common) / math.sqrt(2)
        halts = []
        if rng.random() < .03:                                  # a halt, then a jump of either sign
            a = float(rng.uniform(320, 20000))
            b = a + 300 * int(rng.integers(1, 4))
            keep = (t < a) | (t >= b)
            t, step = t[keep], step[keep]
            j = int(np.searchsorted(t, b))
            if j < len(t):
                step[j] += rng.choice([-1, 1]) * .05
            halts = [(a, b)]
        base = float(rng.uniform(20, 200))
        if skill:
            m = t < 300
            step[~m] += skill * own * .02 * np.clip(step[m].sum() / (own * .02 * math.sqrt(300 / I.CLOSE)), -3, 3) * np.diff(t, prepend=0)[~m] / I.CLOSE
        p = base * np.cumprod(1 + np.maximum(step, -.5))              # symmetric steps: an exact martingale
        half = p * rng.uniform(.5e-4, 3e-4)
        busy = math.exp(rng.normal(0, .5)) * own
        size = rng.integers(1, 30, len(t)) * 100.0 * busy
        shown = rng.integers(1, 20, (2, len(t))) * 100.0
        full = I.Tape(t, p, size, t, p - half, p + half, *shown)
        usual = 60 * 1550.0
        pick = rng.random(len(t)) < .35                          # the part of the tape that IEX prints
        lag = rng.exponential(.3, int(pick.sum()))
        iex = I.Tape(t[pick], p[pick], size[pick], t[pick], (p - half * 2)[pick], (p + half * 2)[pick], shown[0][pick], shown[1][pick], t[pick] + lag, t[pick] + lag)
        # the next morning: a jump of either sign, then a martingale with thin bids
        u = np.sort(np.r_[0.0, rng.uniform(0, 1800, 39)])
        q = float(p[-1]) * (1 + float(np.clip(rng.normal(0, .02), -.5, .5))) * np.cumprod(1 + rng.normal(0, 3e-4, 40))
        nxt = I.Tape(u, q, np.full(40, 100.0), u, q * (1 - 2e-4), q * (1 + 2e-4), *(rng.integers(5, 40, (2, 40)) * 1000.0))
        out[f"S{i:03d}"] = (full, iex, base * .02, usual * .35, usual, halts, nxt)
    return out


def trades(rng, sessions: int, stocks: int, skill: float, share: float, react: float) -> dict[str, list]:
    """All filled trades of versions B and C: (session, features, gross bps, net bps, result)."""
    out = {"B": [], "C": []}
    state = 0.0
    for d in range(sessions):
        state = .9 * state + rng.normal(0, .2)
        day = session(rng, stocks, math.exp(state), skill)
        for v in out:
            sent = 302.0 if v == "B" else 300 + 900 + float(rng.exponential(60))
            seen = {}
            for s, (full, iex, atr, vi, vs, _, _) in day.items():
                if v == "B":
                    seen[s] = I.Stock(atr, vi, vs, iex)
                else:                                            # C sees the whole tape, 15 minutes late
                    seen[s] = I.Stock(atr, vs, vs, I.Tape(full.t, full.p, full.s, full.qt, full.bid, full.ask, full.bs, full.as_, full.t + 900, full.qt + 900))
            for o in I.decide(seen, sent, 1e5)[0]:
                full, *_, halts, nxt = day[o.symbol]
                r = I.simulate(o, full, FEES.on(DAY), halts, next_day=nxt, share=share, react=react)
                if r.qty:
                    out[v].append((d, o.x, (r.pnl + r.stress) / r.planned_value * 1e4, r.bps, r))
    return out


def judge(tr: dict[str, list], train: int, sessions: int, W: np.ndarray, net: bool) -> dict:
    p, info = {}, {}
    for v, rows in tr.items():
        d = np.array([r[0] for r in rows])
        x, y = np.array([r[1] for r in rows], float), np.array([r[3 if net else 2] for r in rows])
        usd = np.array([r[4].pnl + (0 if net else r[4].stress) for r in rows])
        a = d < train
        day, n = d[~a] - train, sessions - train
        daily = np.bincount(day, weights=usd[~a], minlength=n)
        p[v] = I.daily_test(daily, W)
        info[v] = {"bps": float(y[~a].mean()), "trades_a_day": len(day) / n}
        for name, (s, chosen) in I.scores(x[a], y[a], x[~a]).items():
            r = I.rank_test(s, chosen, y[~a], day, n, W)
            p[f"{v}:{name}"] = r["p"]
            info[f"{v}:{name}"] = {"within_session": r["within_session"], "top_minus_rest_bps": r["top_minus_rest_bps"]}
    h = I.holm(p)
    return {"p": p, "rejected": sorted(k for k in h if h[k]["reject"]), "info": info}


def world(job) -> dict:
    seed, kind, sessions, train, stocks, share, react, draws = job
    rng = np.random.default_rng([20261222, seed])
    tr = trades(rng, sessions, stocks, .5 if kind == "skill" else 0.0, share, react)
    W = I.draws(sessions - train, draws)
    out = {"seed": seed, "counts": {v: len(r) for v, r in tr.items()},
           "gross_bps": {v: float(np.mean([x[2] for x in r])) for v, r in tr.items()}, "net_bps": {v: float(np.mean([x[3] for x in r])) for v, r in tr.items()},
           "sd_bps": {v: float(np.std([x[2] for x in r])) for v, r in tr.items()},
           "partial": float(np.mean([x[4].status == "partial" for r in tr.values() for x in r])),
           "overnight": sum(x[4].reason == "forced_overnight" for r in tr.values() for x in r),
           "unprotected_r": [float(-x[4].unprotected / x[4].planned_risk) for r in tr.values() for x in r],
           "loss_r": [float(-x[4].r) for r in tr.values() for x in r]}
    out["gross"] = judge(tr, train, sessions, W, False)
    out["net"] = judge(tr, train, sessions, W, True)
    return out


def summarize(rs: list[dict], kind: str) -> dict:
    n = len(rs)
    k = sum(bool(r["gross"]["rejected"]) for r in rs)
    tests = sorted(rs[0]["gross"]["p"])
    out = {"kind": kind, "worlds": n, "worlds_with_a_rejection": k, "rate": k / n, "worlds_with_a_rejection_after_costs": sum(bool(r["net"]["rejected"]) for r in rs),
           "single_tests_below_5pct": {t: round(float(np.mean([r["gross"]["p"][t] < .05 for r in rs])), 4) for t in tests},
           "rejections": {t: sum(t in r["gross"]["rejected"] for r in rs) for t in tests if any(t in r["gross"]["rejected"] for r in rs)},
           "trades": int(sum(sum(r["counts"].values()) for r in rs)), "partial_fills": round(float(np.mean([r["partial"] for r in rs])), 3),
           "forced_overnight": int(sum(r["overnight"] for r in rs))}
    for v in "BC":
        g = np.array([r["gross_bps"][v] for r in rs])
        out[f"gross_bps_{v}"] = {"mean": round(float(g.mean()), 3), "standard_error": round(float(g.std(ddof=1) / math.sqrt(n)), 3) if n > 1 else None}
        out[f"net_bps_{v}"] = round(float(np.mean([r["net_bps"][v] for r in rs])), 3)
    for q in ("unprotected_r", "loss_r"):
        a = np.concatenate([r[q] for r in rs])
        out[q] = {f"p{x}": round(float(np.quantile(a, x / 100)), 2) for x in (50, 95, 99)} | {"max": round(float(a.max()), 2)}
    return out


def study(kind: str, worlds: int, sessions=160, train=60, stocks=40, share=I.TAKE, react=I.REACT, draws=1000, first=0, procs=None) -> dict:
    jobs = [(first + s, kind, sessions, train, stocks, share, react, draws) for s in range(worlds)]
    if procs == 1:
        rs = [world(j) for j in jobs]
    else:
        with Pool(procs or os.cpu_count()) as pool:
            rs = pool.map(world, jobs, chunksize=1)
    return summarize(rs, kind) | {"sessions": sessions, "train": train, "stocks": stocks, "share_of_displayed": share, "reaction_s": react}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worlds", type=int, default=200)
    ap.add_argument("--skill-worlds", type=int, default=20)
    ap.add_argument("--grid-worlds", type=int, default=6)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    out = {"note": "Invented prices only. It tests the machine, not the market.", "null": study("null", a.worlds), "skill": study("skill", a.skill_worlds, first=10_000)}
    out["grid"] = [study("null", a.grid_worlds, share=s, react=r, first=20_000) for s in (.05, .10, .25, .50) for r in (.25, 1, 5, 10)]
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(json.dumps({k: out[k] for k in ("null", "skill")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
