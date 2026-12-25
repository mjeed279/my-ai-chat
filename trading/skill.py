"""How good must a ranking of opportunities be before selective size beats fixed size?

A design tool, not a strategy: the scores are built from the outcomes themselves, with a
chosen quality, so every number is a theoretical ceiling that nobody could have traded. The
shares of draws won describe this experiment; they are not probabilities of future success.

- Quality = Spearman correlation between the score and the trade's net return.
- The top 1/5/10/20 % of scores get ``mult`` times the size of the other trades. Then both
  books are scaled to the same daily Expected Shortfall (95 %), so size alone never wins.
- Where the base book loses money, equal ES makes any concentrated book smaller, so it "wins"
  by trading less. Read the no-edge rows with that in mind.
- Every draw resamples sessions (stationary bootstrap, mean block 10) and draws new scores, so
  the ranges carry both kinds of uncertainty.
- Scenarios: mistakes concentrated at the top, quality that comes and goes, a ranking that
  fails (or reverses) when volatility is high, half the edge, no edge, costs that grow with
  the size of the position.

    python -m trading.skill --out skill.json
"""

from __future__ import annotations

import argparse
import json
import math
import os

import numpy as np

from .confirm import PREREG
from .opportunity import ranks

SHARES = (0.01, 0.05, 0.10, 0.20)
MULTS = (2, 4, 10, 40)
QUALITY = (-0.05, 0.0, 0.02, 0.05, 0.08, 0.10, 0.15, 0.20, 0.30)
SCENARIOS = ("clean", "top_errors", "unstable", "fails_high_vol", "reverses_high_vol", "half_edge", "no_edge", "size_costs")
YEAR = 252


def expected_shortfall(x: np.ndarray, level: float = 0.95) -> float:
    """Mean loss of the worst (1 - level) of sessions, as a positive number."""
    if not len(x) or not np.isfinite(x).all():
        raise ValueError("expected shortfall of missing returns")      # NaN sorts last: a lost day would pass for a good one
    k = max(1, int(round((1 - level) * len(x))))
    return float(-np.partition(x, k - 1)[:k].mean())


def normal_scores(y: np.ndarray) -> np.ndarray:
    from statistics import NormalDist
    inv = NormalDist().inv_cdf
    r = (ranks(y) + 0.5) / len(y)
    return np.array([inv(min(max(v, 1e-9), 1 - 1e-9)) for v in r])


def score(z: np.ndarray, quality, rng) -> np.ndarray:
    """A score whose Spearman correlation with the outcome is about ``quality`` (scalar or per trade)."""
    rho = 2 * np.sin(np.pi * np.asarray(quality, float) / 6)
    return rho * z + np.sqrt(1 - rho ** 2) * rng.standard_normal(len(z))


def quality_path(name: str, q: float, day: np.ndarray, high: np.ndarray, rng) -> np.ndarray:
    """Quality per trade under a scenario; its average stays near q except where it fails."""
    out = np.full(len(day), q)
    if name == "unstable":                    # half-year stretches at 0 or 2q
        block = day // 126
        out = q * 2 * (rng.random(block.max() + 1) < 0.5)[block]
    elif name == "fails_high_vol":
        out[high] = 0.0
    elif name == "reverses_high_vol":
        out[high] = -q
    return out


def pick(s: np.ndarray, share: float) -> np.ndarray:
    k = max(1, int(round(share * len(s))))
    m = np.zeros(len(s), bool)
    m[np.argpartition(-s, k - 1)[:k]] = True
    return m


def spoil_top(m: np.ndarray, rng, wrong: float = 0.5) -> np.ndarray:
    """Replace half of the picks with trades taken at random from the rest."""
    a, b = np.flatnonzero(m), np.flatnonzero(~m)
    k = min(int(round(wrong * len(a))), len(b))
    out = m.copy()
    out[rng.choice(a, k, replace=False)] = False
    out[rng.choice(b, k, replace=False)] = True
    return out


def resample(day: np.ndarray, sessions: int, block: float, rng) -> tuple[np.ndarray, np.ndarray]:
    """(trade indices, their new session numbers) of one stationary bootstrap of sessions."""
    new = rng.random(sessions) < 1 / block
    new[0] = True
    st = rng.integers(0, sessions, sessions)
    run = np.maximum.accumulate(np.where(new, np.arange(sessions), 0))
    src = (st[run] + np.arange(sessions) - run) % sessions
    start = np.searchsorted(day, np.arange(sessions + 1))
    n = start[src + 1] - start[src]
    idx = np.repeat(start[src], n) + (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n))
    return idx, np.repeat(np.arange(sessions), n)


def experiment(bps: np.ndarray, day: np.ndarray, sessions: int, high: np.ndarray, draws: int = 400, seed: int = 20261222,
               quality=QUALITY, scenarios=SCENARIOS) -> dict:
    """``bps``: net return per trade on its notional; ``day``: sorted session number; ``high``: high-volatility trade."""
    rng = np.random.default_rng(seed)
    z = normal_scores(bps)
    keys = [(sc, q, sh, m) for sc in scenarios for q in quality for sh in SHARES for m in MULTS]
    gain = {k: np.empty(draws) for k in keys}
    for j in range(draws):
        idx, d = resample(day, sessions, 10, rng)
        base_y, zz, hi = bps[idx] / 1e4, z[idx], high[idx]
        for sc in scenarios:
            y = base_y - (0.5 if sc == "half_edge" else 1.0 if sc == "no_edge" else 0.0) * bps.mean() / 1e4
            fixed = np.bincount(d, weights=y, minlength=sessions)
            es0 = expected_shortfall(fixed)
            for q in quality:
                s = score(zz, quality_path(sc, q, d, hi, rng), rng)
                for sh in SHARES:
                    m = pick(s, sh)
                    if sc == "top_errors":
                        m = spoil_top(m, rng)
                    extra = np.bincount(d, weights=np.where(m, y, 0.0), minlength=sessions)
                    for mult in MULTS:
                        x = fixed + (mult - 1) * extra
                        if sc == "size_costs":       # 0.5 bp x sqrt(size) more than the base trade pays
                            x = x - np.bincount(d, weights=np.where(m, mult * 0.5e-4 * (math.sqrt(mult) - 1), 0.0), minlength=sessions)
                        gain[(sc, q, sh, mult)][j] = (x.mean() * es0 / expected_shortfall(x) - fixed.mean()) * YEAR
    out: dict = {}
    for (sc, q, sh, m), g in gain.items():
        out.setdefault(sc, {}).setdefault(f"{q:g}", {}).setdefault(f"{sh:g}", {})[str(m)] = {
            "gain_median": round(float(np.median(g)), 5), "p05": round(float(np.quantile(g, .05)), 5), "p95": round(float(np.quantile(g, .95)), 5),
            "share_better": round(float((g > 0).mean()), 4)}
    return out


def needed(res: dict, target: float = 0.95) -> dict:
    """Smallest tested quality from which selective size wins in ``target`` of the draws and never less above it."""
    out = {}
    for sc, by in res.items():
        qs = sorted(by, key=float)
        for sh in (f"{s:g}" for s in SHARES):
            for m in map(str, MULTS):
                ok = [by[q][sh][m]["share_better"] >= target for q in qs]
                first = next((qs[i] for i in range(len(qs)) if all(ok[i:])), None)
                out.setdefault(sc, {}).setdefault(sh, {})[m] = None if first is None else float(first)
    return out


def picks(bps: np.ndarray, draws: int = 400, seed: int = 20261222, quality=QUALITY) -> dict:
    """What the picks look like at each quality: hits, false alarms and money."""
    rng = np.random.default_rng(seed)
    z, out = normal_scores(bps), {}
    for q in quality:
        for sh in SHARES:
            truth, acc = pick(bps, sh), []
            for _ in range(draws):
                m = pick(score(z, q, rng), sh)
                acc.append(((m & truth).sum() / m.sum(), bps[m].mean(), (bps[m] <= 0).mean(), bps[m & (bps <= 0)].sum() / m.sum()))
            a = np.mean(acc, axis=0)
            out.setdefault(f"{q:g}", {})[f"{sh:g}"] = {"true_exceptional": round(float(a[0]), 4), "by_chance": sh, "mean_net_bps": round(float(a[1]), 2),
                                                      "losing": round(float(a[2]), 4), "loss_from_false_alarms_bps": round(float(a[3]), 2)}
    return out


def report(r: dict) -> str:
    L = [r["note"], f"{r['trades']} trades, {r['sessions']} sessions, mean net {r['mean_net_bps']} bps", "",
         "what a pick is worth: quality | top 1 / 5 / 10 / 20 %: share truly exceptional, mean net bps"]
    for q, by in r["picks"].items():
        L.append(f"  {q:>5} | " + " | ".join(f"{v['true_exceptional']:>4.0%} {v['mean_net_bps']:>7.1f}" for v in by.values()))
    L.append("yearly gain over fixed size at equal ES, clean ranking, top 10%: median (5-95%), share of draws better")
    for q, by in r["results"]["clean"].items():
        L.append(f"  {q:>5} | " + " | ".join(f"x{m}: {v['gain_median']:+.1%} ({v['p05']:+.1%}..{v['p95']:+.1%}) {v['share_better']:.0%}" for m, v in by["0.1"].items()))
    L.append("quality needed to win in 95% of draws (None = not reached at 0.30): top 1 / 5 / 10 / 20 %, each x2 x4 x10 x40")
    for sc, by in r["needed_95"].items():
        L.append(f"  {sc:<18} " + " | ".join(" ".join(str(v) for v in m.values()) for m in by.values()))
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default=os.path.join(PREREG, "qqq-2016-2023.result.json"))
    ap.add_argument("--draws", type=int, default=400)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    with open(a.result, encoding="utf-8") as f:
        r = json.load(f)
    days = [d for d, v in r["daily_returns"]["values"].items() if v is not None]
    num = {d: i for i, d in enumerate(days)}
    ts = r["trades"]
    bps = np.array([t[6] / (t[3] * t[4]) * 1e4 for t in ts])
    day = np.array([num[t[0][:10]] for t in ts])
    x = np.array([r["daily_returns"]["values"][d] for d in days])
    vol = np.array([np.std(x[max(0, i - 20):i]) if i >= 20 else np.nan for i in range(len(x))])      # known before the day
    high = np.nan_to_num(vol, nan=0.0)[day] > np.nanquantile(vol, 0.75)
    res = experiment(bps, day, len(days), high, a.draws)
    out = {"note": "Synthetic scores built from the outcomes: a theoretical ceiling, not tradable; shares of draws are not probabilities of future success.",
           "trades": len(ts), "sessions": len(days), "mean_net_bps": round(float(bps.mean()), 3), "draws": a.draws,
           "picks": picks(bps), "results": res, "needed_95": needed(res), "needed_80": needed(res, 0.80)}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(out, f, separators=(",", ":"))
    print(report(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
