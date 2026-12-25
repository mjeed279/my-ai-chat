"""Batch 1-b, tracks B and C: features known before entry, and two exit variants.

Rules in ``trading/prereg/batch1b.json``. The base strategy, engine and costs are those of
``trading/confirm.py``; variants are overlays on the base trades, so the base decisions never
change. Features use bars up to the close of the signal bar.

Version note: both registered phases have run (``prereg/batch1b.*.result.json``, runs 51056372366
and 51068224684); their files name the commits that reproduce them, e85d7a1 (phase 1) and 5a8fa9c
(phase 2): `git show <commit>:trading/opportunity.py`. Changed since, without running them again: a feature that cannot be measured is
missing instead of neutral, a missing value stops a test instead of lowering its p-value
(``step_down``), and size weights are normalised with earlier trades only (``sized``).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

import numpy as np

from . import confirm as C
from .backtest import Backtester
from .data import separate
from .risk import RiskLimits
from .strategies.noise import NoiseBoundaryMomentum

FEATURES = ("rvol", "strength", "volatility", "gap", "efficiency")
MODELS = ("ridge", "trees")
TESTS = FEATURES + MODELS
SEED = 20261222


@dataclass
class Row:
    """One base trade with what was known at its signal."""
    trade: object
    stop: float
    x: tuple


class Signals(NoiseBoundaryMomentum):
    """The base strategy, noting its boundary at every entry signal."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.notes: dict = {}

    def on_bar(self, bar, position):
        out = super().on_bar(bar, position)
        for s in out:
            if s.side:
                d = self.today[bar.symbol]
                sig = self.sigma(bar.symbol, d.last_check)
                ref = s.stop
                width = ref * sig
                self.notes[bar.ts] = (s.side, s.stop, (s.side * (bar.close - ref) - width) / width if width > 0 else math.nan,
                                      s.side * (d.open / d.prev_close - 1))
        return out


def base_run(good: dict, cfg: dict, mult: float = 1.0):
    """(rows, daily returns, start-of-day equity) of the base strategy, with features."""
    s = cfg["strategy"]
    days = sorted(good)
    start = days[cfg["data"]["warmup_sessions"]]
    strat = Signals(lookback=s["lookback"], every=s["every"], allow_short=s["allow_short"], min_history=s["min_history"], trade_from=start)
    costs = C.DatedCosts(cfg["costs"], mult)
    eq0 = cfg["engine"]["equity"]
    res = Backtester(C.Dated(strat, costs), RiskLimits(allow_short=s["allow_short"], max_drawdown_frac=1.0), costs, eq0).run(
        [b for d in days for b in good[d]])
    closes = {ts.date(): eq for ts, eq in res.equity_curve}
    rets, eq_start, prev = {}, {}, eq0
    for d in days:
        if d >= start:
            rets[d], eq_start[d] = closes[d] / prev - 1, prev
        prev = closes[d]
    cum = {d: np.cumsum([b.volume for b in good[d]]) for d in days}
    mins = {d: [(b.ts.hour - 9) * 60 + b.ts.minute - 30 for b in good[d]] for d in days}
    rng = {d: (max(b.high for b in good[d]) / min(b.low for b in good[d]) - 1) * 100 for d in days}
    pos = {d: i for i, d in enumerate(days)}

    def cum_at(d: date, m: int) -> float:
        i = int(np.searchsorted(mins[d], m, side="right")) - 1
        return float(cum[d][i]) if i >= 0 else 0.0

    rows = []
    for t in res.trades:
        d = t.entry_ts.date()
        past = days[max(0, pos[d] - 14):pos[d]]
        known = [b for b in good[d] if b.ts < t.entry_ts]                 # the signal bar is the last of these
        sig = known[-1]
        side, stop, strength, gap = strat.notes[sig.ts]
        m = (sig.ts.hour - 9) * 60 + sig.ts.minute - 30
        usual = float(np.mean([cum_at(p, m) for p in past]))
        path = [known[0].open] + [b.close for b in known]
        length = float(np.abs(np.diff(path)).sum())
        rows.append(Row(t, stop, (cum_at(d, m) / usual if usual > 0 else math.nan, strength, float(np.mean([rng[p] for p in past])),
                                  gap, side * (path[-1] - path[0]) / length if length > 0 else math.nan)))
    return rows, rets, eq_start


# ---------------------------------------------------------------- statistics

def ranks(x: np.ndarray) -> np.ndarray:
    _, inv, cnt = np.unique(x, return_inverse=True, return_counts=True)
    return (np.cumsum(cnt) - (cnt + 1) / 2)[inv]


def slope_t(x, y) -> float:
    """Does the MEAN outcome rise with the rank of x? Heteroskedasticity-robust t of the slope.

    Not a rank correlation of the outcomes: on random prices a trend trade that starts far
    from its stop wins more often and smaller, so its *rank* moves with such features while
    its mean does not. A rehearsal on random walks showed that false positive (z = 4)."""
    if not (np.isfinite(np.asarray(x, float)).all() and np.isfinite(np.asarray(y, float)).all()):
        raise ValueError("missing values in a test statistic")
    a = ranks(np.asarray(x, float))
    a = a - a.mean()
    e = np.asarray(y, float) - np.mean(y)
    if not a.any():
        return 0.0
    e = e - a * (a @ e) / (a @ a)
    den = math.sqrt(float(((a * e) ** 2).sum()))
    return float(a @ (np.asarray(y, float) - np.mean(y))) / den if den > 0 else 0.0


def outcome(row: Row) -> float:
    """Net return of the trade in bps of its notional, over the usual daily range (percent)
    known before the entry."""
    t = row.trade
    return t.net_pnl / (t.qty * t.entry_price) * 1e4 / row.x[2]


def step_down(obs: np.ndarray, null: np.ndarray) -> np.ndarray:
    """Romano-Wolf adjusted p-values: ``obs`` (k,), ``null`` (draws, k), larger = stronger.

    A missing value is refused: ``NaN >= obs`` is false, so every draw lost to a NaN would count as
    a draw the strategy had beaten (half a null of NaN once turned p = 0.28 into 0.14)."""
    if not len(null) or not (np.isfinite(obs).all() and np.isfinite(null).all()):
        raise ValueError("missing values in a null distribution")
    order = np.argsort(-obs)
    p, last = np.empty(len(obs)), 0.0
    for i, k in enumerate(order):
        top = null[:, order[i:]].max(axis=1)
        last = max(last, (1 + np.sum(top >= obs[k])) / (len(null) + 1))
        p[k] = last
    return p


def fit_predict(kind: str, X, y, Z) -> np.ndarray:
    """Predictions for ``Z``; NaN where a feature is missing. Training rows must be complete."""
    if not len(X) or not (np.isfinite(X).all() and np.isfinite(y).all()):
        raise ValueError("no training rows, or missing values in them")
    gone = ~np.isfinite(Z).all(axis=1)
    if gone.any():
        out = np.full(len(Z), np.nan)
        if not gone.all():
            out[~gone] = fit_predict(kind, X, y, Z[~gone])
        return out
    if kind == "ridge":
        mu, sd = X.mean(0), X.std(0)
        sd = np.where(sd > 0, sd, 1)
        A, B = (X - mu) / sd, (Z - mu) / sd
        return B @ np.linalg.solve(A.T @ A + 10 * np.eye(A.shape[1]), A.T @ (y - y.mean())) + y.mean()
    from catboost import CatBoostRegressor
    m = CatBoostRegressor(iterations=100, depth=2, learning_rate=0.05, random_seed=0, thread_count=2, verbose=False, allow_writing_files=False)
    return m.fit(X, y).predict(Z)


def before(when: np.ndarray, first) -> np.ndarray:
    """Which rows may teach a model that is judged from ``first`` on: all earlier ones but those of the
    last session, so that one session lies between."""
    early = when < first
    return early & (when != when[early].max()) if early.any() else early


def walk(kind: str, X, y, year, tests, when=None) -> tuple[np.ndarray, np.ndarray]:
    """Out-of-sample predictions for ``tests`` years, each trained on all earlier years. Every trade
    ends in its own session; with ``when`` (the day of each row) one more session is left out between."""
    idx, pred = [], []
    for t in tests:
        te = np.flatnonzero(year == t)
        if len(te):
            idx.append(te)
            tr = year < t
            if when is not None:
                tr = before(when, when[te].min())
                separate(when[tr], when[te], when)
            pred.append(fit_predict(kind, X[tr], y[tr], X[te]))
    return np.concatenate(idx), np.concatenate(pred)


def explore(X, y, year, test_years, shifts: int = 1000, min_shift: int = 30, seed: int = SEED, models=MODELS, when=None) -> dict:
    """The 7 tests with their joint circular-shift null."""
    names = FEATURES + tuple(models)

    def scores(v):
        out = [slope_t(X[:, k], v) for k in range(len(FEATURES))]
        for m in models:
            i, p = walk(m, X, v, year, test_years, when)
            out.append(slope_t(p, v[i]))
        return np.array(out)
    raw = scores(y)
    pool = np.arange(min_shift, len(y) - min_shift)
    if not len(pool):
        raise ValueError(f"{len(y)} trades are too few for a circular-shift null")
    picks = np.random.default_rng(seed).choice(pool, size=min(shifts, len(pool)), replace=False)
    null = np.array([scores(np.roll(y, int(s))) for s in picks])
    mu, sd = null.mean(0), null.std(0)
    one = np.where(sd > 0, sd, 1)                              # a constant feature scores 0 in every draw: no evidence
    z, zn = (raw - mu) / one, (null - mu) / one
    single = len(FEATURES)
    z[:single], zn[:, :single] = np.abs(z[:single]), np.abs(zn[:, :single])
    adj = step_down(z, zn)
    return {n: {"t": round(float(raw[k]), 3), "null_mean": round(float(mu[k]), 4), "null_sd": round(float(sd[k]), 4),
                "z": round(float(z[k]), 2), "p_adjusted": round(float(adj[k]), 4)} for k, n in enumerate(names)}


# ---------------------------------------------------------------- exits

def exit_variants(rows: list[Row], good: dict, cfg: dict) -> dict[str, dict[date, float]]:
    """Daily P&L difference (USD) against the base for E1 and E2."""
    costs = C.DatedCosts(cfg["costs"])
    diff = {"E1": defaultdict(float), "E2": defaultdict(float)}
    detail = {"E1": 0, "E2": 0}
    for i, r in enumerate(rows):
        t, d = r.trade, r.trade.entry_ts.date()
        half = t.qty // 2
        if not half:
            continue
        costs.day = d
        s, bars = t.side, good[d]
        at = {b.ts: j for j, b in enumerate(bars)}
        e, x = at[t.entry_ts], at[t.exit_ts]
        fee = lambda px: costs.fees(-s, half, px)  # noqa: E731
        base = s * half * t.exit_price - fee(t.exit_price)
        # E1: half at +1R, looked for until the base exit
        goal = t.entry_price + s * abs(t.entry_price - r.stop)
        for j in range(e, x + 1):
            b = bars[j]
            if j == x and t.exit_reason in ("signal_exit", "stop_gap"):
                break                                                  # out at this open already
            if j > e and s * (b.open - goal) > 0:
                px = costs.market_fill(-s, b.open, bars[j - 1], half)
            elif s * ((b.low if s > 0 else b.high) - r.stop) <= 0:
                break                                                  # stop first
            elif s * ((b.high if s > 0 else b.low) - goal) > 0:
                px = goal
            else:
                continue
            diff["E1"][d] += s * half * px - fee(px) - base
            detail["E1"] += 1
            break
        # E2: half of a signal exit stays on
        if t.exit_reason == "signal_exit":
            nxt = rows[i + 1].trade if i + 1 < len(rows) and rows[i + 1].trade.entry_ts.date() == d else None
            px = None
            for j in range(x, len(bars)):
                b, ref = bars[j], bars[j - 1]
                if nxt is not None and b.ts == nxt.entry_ts:
                    px = costs.market_fill(-s, b.open, ref, half)
                elif s * (b.open - r.stop) <= 0:
                    px = costs.market_fill(-s, b.open, ref, half)
                elif s * ((b.low if s > 0 else b.high) - r.stop) <= 0:
                    px = costs.market_fill(-s, r.stop, ref, half)
                elif b.ts.time() >= RiskLimits().flatten_at or j == len(bars) - 1:
                    px = costs.market_fill(-s, b.close, b, half)
                if px is not None:
                    break
            diff["E2"][d] += s * half * px - fee(px) - base
            detail["E2"] += 1
    return {k: dict(v) for k, v in diff.items()}, detail


def thirds(x: np.ndarray) -> tuple[float, float]:
    return float(np.quantile(x, 1 / 3)), float(np.quantile(x, 2 / 3))


def sized(rows: list[Row], score: np.ndarray, cuts, sign: float) -> dict[date, float]:
    """Daily P&L difference (USD) of size 0.5/1/1.5 by thirds. Each weight is divided by the mean
    weight of the trades before it (and one ordinary trade), so the size of a trade never depends on
    later ones; the mean size is therefore the base's only approximately. No score = ordinary size."""
    s = sign * score
    lo, hi = sorted(sign * c for c in cuts)
    w = np.where(s < lo, 0.5, np.where(s > hi, 1.5, 1.0))
    w = w / ((1 + np.cumsum(w) - w) / (1 + np.arange(len(w))))
    w[np.isnan(s)] = 1.0
    out: dict = defaultdict(float)
    for r, k in zip(rows, w):
        out[r.trade.entry_ts.date()] += (k - 1) * r.trade.net_pnl
    return dict(out)


def joint(diffs: dict[str, dict[date, float]], eq_start: dict, block: float, draws: int, seed: int) -> dict:
    """One-sided tests of a positive mean daily difference, Romano-Wolf over all of them."""
    names, days = list(diffs), sorted(eq_start)
    M = np.array([[diffs[n].get(d, 0.0) / eq_start[d] for n in names] for d in days])
    n = len(M)
    rng = np.random.default_rng(seed)
    mu, sd = M.mean(0), M.std(0)
    sd = np.where(sd > 0, sd, 1)
    t = mu / sd * math.sqrt(n)
    null = np.empty((draws, len(names)))
    for j in range(draws):
        new = rng.random(n) < 1 / block
        new[0] = True
        st = rng.integers(0, n, n)
        run = np.maximum.accumulate(np.where(new, np.arange(n), 0))
        S = M[(st[run] + np.arange(n) - run) % n]
        ssd = S.std(0)
        null[j] = (S.mean(0) - mu) / np.where(ssd > 0, ssd, 1) * math.sqrt(n)
    adj = step_down(t, null)
    return {k: {"mean_daily_diff_bps": round(float(mu[i] * 1e4), 4), "t": round(float(t[i]), 2), "p_adjusted": round(float(adj[i]), 4),
                "total_diff_usd": round(sum(diffs[k].values()), 2)} for i, k in enumerate(names)}


def phase1(good: dict, cfg: dict, split: str, shifts: int = 1000, models=MODELS) -> tuple[dict, tuple]:
    rows, rets, eq = base_run(good, cfg)
    X = np.array([r.x for r in rows])
    y = np.array([outcome(r) for r in rows])
    when = np.array([r.trade.entry_ts.date() for r in rows])
    full = np.isfinite(X).all(axis=1)                          # a trade with an unmeasured feature is counted, not tested
    X, y, when = X[full], y[full], when[full]
    year = np.array([d.year for d in when])
    ex = when <= date.fromisoformat(split)
    tests = sorted(set(year[ex]))[2:]
    res = explore(X[ex], y[ex], year[ex], tests, shifts=shifts, models=models, when=when[ex])
    learn = before(when, when[~ex].min()) if (~ex).any() else ex
    separate(when[learn], when[~ex], when)
    for k, n in enumerate(FEATURES):
        res[n]["check_t"] = round(slope_t(X[~ex][:, k], y[~ex]), 3)
    for m in models:
        res[m]["check_t"] = round(slope_t(fit_predict(m, X[learn], y[learn], X[~ex]), y[~ex]), 3)
    for n, r in res.items():
        same = r["check_t"] > 0 if n in MODELS else r["check_t"] * r["t"] > 0
        r["passes"] = bool(r["p_adjusted"] < 0.05 and same)
    diffs, count = exit_variants(rows, good, cfg)
    ev = {k: {"changed_trades": count[k], "total_diff_usd": round(sum(v.values()), 2)} for k, v in diffs.items()}
    rowsout = [[r.trade.entry_ts.isoformat(), r.trade.side, round(outcome(r), 5), *(round(v, 6) if math.isfinite(v) else None for v in r.x)] for r in rows]
    return {"trades": {"explore": int(ex.sum()), "check": int((~ex).sum()), "unmeasured": int((~full).sum())}, "tests": res, "passing": [n for n in res if res[n]["passes"]],
            "exits_described_2016_2023": ev, "rows_header": ["entry", "side", "outcome", *FEATURES], "rows": rowsout,
            "base_daily": {str(d): round(v, 9) for d, v in rets.items()},
            "exit_daily_diff": {k: {str(d): round(v.get(d, 0.0) / eq[d], 9) for d in eq} for k, v in diffs.items()}}, (rows, rets, eq, good)


def phase2(good: dict, cfg: dict, first: str, explore_rows: list, passing: list[str], test: dict) -> dict:
    """The one confirmation run. ``explore_rows`` are phase 1's rows up to the explore end."""
    rows, rets, eq = base_run(good, cfg)
    start = date.fromisoformat(first)
    rows = [r for r in rows if r.trade.entry_ts.date() >= start]
    eq = {d: v for d, v in eq.items() if d >= start}
    diffs, count = exit_variants(rows, good, cfg)
    diffs = {k: {d: x for d, x in v.items() if d >= start} for k, v in diffs.items()}
    XE = np.array([r[3:] for r in explore_rows], float)
    yE = np.array([r[2] for r in explore_rows], float)
    full = np.isfinite(XE).all(axis=1)
    full &= before(np.array([date.fromisoformat(r[0][:10]) for r in explore_rows]), start)      # one session between learning and judging
    XE, yE = XE[full], yE[full]
    X = np.array([r.x for r in rows])
    for n in passing:
        if n in FEATURES:
            k = FEATURES.index(n)
            diffs[f"size_by_{n}"] = sized(rows, X[:, k], thirds(XE[:, k]), math.copysign(1, slope_t(XE[:, k], yE)))
        else:
            diffs[f"size_by_{n}"] = sized(rows, fit_predict(n, XE, yE, X), thirds(fit_predict(n, XE, yE, XE)), 1.0)
    out = joint(diffs, eq, test["mean_block_days"], test["draws"], test["seed"])
    for v in out.values():
        v["confirmed"] = bool(v["p_adjusted"] < test["alpha_one_sided"] and v["mean_daily_diff_bps"] > 0)
    return {"trades": len(rows), "sessions": len(eq), "tests": out, "changed_trades": count,
            "base_daily": {str(d): round(rets[d], 9) for d in eq},
            "daily_diff": {k: {str(d): round(v.get(d, 0.0) / eq[d], 9) for d in eq} for k, v in diffs.items()}}


def joint_sharpe(base: np.ndarray, others: dict[str, np.ndarray], block: float, draws: int, seed: int) -> dict:
    """One-sided tests that each series has a higher Sharpe than ``base`` on the same days."""
    names = list(others)
    M = np.column_stack([base] + [others[n] for n in names])
    n = len(M)
    sr = lambda A: A.mean(0) / np.where(A.std(0) > 0, A.std(0), 1) * math.sqrt(252)  # noqa: E731
    obs = sr(M)
    d = obs[1:] - obs[0]
    rng = np.random.default_rng(seed)
    null = np.empty((draws, len(names)))
    for j in range(draws):
        new = rng.random(n) < 1 / block
        new[0] = True
        st = rng.integers(0, n, n)
        run = np.maximum.accumulate(np.where(new, np.arange(n), 0))
        s = sr(M[(st[run] + np.arange(n) - run) % n])
        null[j] = s[1:] - s[0] - d
    sd = null.std(0)
    sd = np.where(sd > 0, sd, 1)
    adj = step_down(d / sd, null / sd)
    return {k: {"sharpe_minus_fixed": round(float(d[i]), 3), "p_adjusted": round(float(adj[i]), 4)} for i, k in enumerate(names)}
