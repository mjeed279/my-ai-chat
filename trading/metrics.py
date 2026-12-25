"""Performance metrics computed from a backtest Result.

Returns are in time order everywhere: ``daily_returns`` refuses a curve that goes back in time.
PSR and DSR assume independent days unless corrected. ``variance_inflation`` widens their standard
error for serial correlation and never narrows it. It takes the largest of several estimates of the
long-run variance: Newey-West with the short standard lag, with the lag the data ask for, and the
variance that a stationary bootstrap with blocks of 5, 10, 20 and 40 days would give (in closed form, nothing
is drawn; 40 needs 2,000 days). Taking the largest costs power when there is no dependence, and it is still an estimate:
dependence much longer than 40 days leaves a trace that no sample of a few hundred days can show.
For a verdict ``confirm.bootstrap`` remains the test.

Every summary carries the 5-95 % range of its mean and of its Sharpe ratio (``interval``).
"""

from __future__ import annotations

import math
from functools import lru_cache
from statistics import NormalDist, mean, pstdev

TRADING_DAYS = 252
EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def daily_returns(equity_curve, initial_equity: float) -> list[float]:
    """Close-to-close returns. After the equity has reached zero there is nothing left to earn a
    return on: those days count 0 (the day of the ruin has its full loss)."""
    if not initial_equity > 0:
        raise ValueError(f"initial equity {initial_equity}")
    closes: dict = {}
    last = None
    for ts, eq in equity_curve:
        if last is not None and ts < last:
            raise ValueError(f"equity curve goes back in time at {ts}")
        last = ts
        closes[ts.date()] = eq
    out, prev = [], initial_equity
    for eq in closes.values():
        out.append(eq / prev - 1 if prev > 0 else 0.0)
        prev = eq
    return out


BLOCKS = (5, 10, 20, 40)
_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(x * y for x, y in zip(a, b)))      # Python 3.12 has it in C


def variance_inflation(rets) -> float:
    """See ``_inflation``; one series is asked for several times in every report."""
    return _inflation(tuple(rets))


@lru_cache(maxsize=256)
def _inflation(rets: tuple) -> float:
    """How much more the mean of these returns varies than that of independent ones: 1 + 2 x a weighted sum
    of autocorrelations. The largest of: Bartlett weights up to lag 4 (n/100)^(2/9); the same up to the
    lag of Newey and West (1994), which grows with the persistence found; the weights of a stationary
    bootstrap with each block length of ``BLOCKS`` that fits fifty times into the sample (a longer one is mostly noise) (Politis and
    Romano 1994, lemma 1). At least 1, so that a chance negative correlation cannot make a result look surer."""
    n = len(rets)
    if n < 3:
        return 1.0
    m = mean(rets)
    d = [float(r - m) for r in rets]
    s0 = sum(x * x for x in d)
    if s0 <= 0:
        return 1.0
    seen: dict[int, float] = {}

    def rho(k: int) -> float:
        if k not in seen:
            seen[k] = _dot(d[k:], d[:n - k]) / s0
        return seen[k]

    def bartlett(lags: int) -> float:
        return 1 + 2 * sum((1 - k / (lags + 1)) * rho(k) for k in range(1, lags + 1))
    short = min(n - 2, int(4 * (n / 100) ** (2 / 9)))
    level, slope = 1 + 2 * sum(rho(k) for k in range(1, short + 1)), 2 * sum(k * rho(k) for k in range(1, short + 1))
    ask = 1.1447 * ((slope / level) ** 2) ** (1 / 3) * n ** (1 / 3) if level > 0 else 0.0
    out = [1.0, bartlett(short), bartlett(max(1, min(n // 4, int(ask))))]
    for block in BLOCKS:
        if n >= 50 * block:
            q = 1 - 1 / block                   # weights below 1 in 1,000 are left out
            last = min(n - 1, int(math.log(1e-3) / math.log(q)))
            out.append(1 + 2 * sum(((1 - k / n) * q ** k + k / n * q ** (n - k)) * rho(k) for k in range(1, last + 1)))
    return max(out)


def interval(rets: list[float], level: float = 0.90) -> dict:
    """The central ``level`` range of the mean daily return (bps) and the yearly Sharpe ratio, with the
    same widened error as the PSR (Mertens 2002 for skew and fat tails). None where nothing can be said."""
    n, sd = len(rets), pstdev(rets) if len(rets) > 1 else 0.0
    none = {"mean_daily_bps_p05": None, "mean_daily_bps_p95": None, "sharpe_p05": None, "sharpe_p95": None}
    if n < 20 or sd == 0:
        return none
    m, wide, z = mean(rets), variance_inflation(rets), NormalDist().inv_cdf(0.5 + level / 2)
    sr, year = m / sd, math.sqrt(TRADING_DAYS)
    skew, kurt = (sum((r - m) ** k for r in rets) / n / sd ** k for k in (3, 4))
    a, b = z * sd * math.sqrt(wide / (n - 1)), z * math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr) * wide / (n - 1))
    return {"mean_daily_bps_p05": round((m - a) * 1e4, 4), "mean_daily_bps_p95": round((m + a) * 1e4, 4),
            "sharpe_p05": round((sr - b) * year, 3), "sharpe_p95": round((sr + b) * year, 3)}


def max_drawdown(values: list[float]) -> float:
    peak, mdd = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak if peak > 0 else 0.0)
    return mdd


def probabilistic_sharpe(rets: list[float], benchmark_sr: float = 0.0) -> float | None:
    """Probability that the true per-period Sharpe exceeds ``benchmark_sr``
    (Bailey and Lopez de Prado), adjusting for skew, fat tails and serial correlation.
    ``rets`` in time order."""
    n = len(rets)
    sd = pstdev(rets) if n > 1 else 0.0
    if n < 3 or sd == 0:
        return None
    m = mean(rets)
    sr = m / sd
    skew = sum((r - m) ** 3 for r in rets) / n / sd ** 3
    kurt = sum((r - m) ** 4 for r in rets) / n / sd ** 4
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr ** 2
    if denom <= 0:
        return None
    return _norm_cdf((sr - benchmark_sr) * math.sqrt((n - 1) / variance_inflation(rets)) / math.sqrt(denom))


def expected_max_sharpe(n_trials: int, n_obs: int, sr_var: float | None = None) -> float:
    """Per-period Sharpe that the best of ``n_trials`` skill-less strategies is expected to
    reach by luck alone (Bailey and Lopez de Prado, False Strategy Theorem). Without a
    measured variance of Sharpe across trials, uses the null estimate 1 / (T - 1)."""
    if n_trials <= 1 or n_obs < 3:
        return 0.0
    v = sr_var if sr_var is not None else 1.0 / (n_obs - 1)
    z = NormalDist().inv_cdf
    return math.sqrt(v) * ((1 - EULER_GAMMA) * z(1 - 1 / n_trials)
                           + EULER_GAMMA * z(1 - 1 / (n_trials * math.e)))


def deflated_sharpe(rets: list[float], n_trials: int, sr_var: float | None = None) -> float | None:
    """Probability that the Sharpe is real after accounting for ``n_trials`` attempts. Without a
    measured variance across trials the null one, 1 / (T - 1), is widened for serial correlation too."""
    if len(rets) < 3:
        return None
    return probabilistic_sharpe(rets, expected_max_sharpe(n_trials, len(rets), variance_inflation(rets) / (len(rets) - 1) if sr_var is None else sr_var))


def summarize(res, n_trials: int = 1) -> dict:
    eq = [e for _, e in res.equity_curve] or [res.initial_equity]
    rets = daily_returns(res.equity_curve, res.initial_equity)
    sd = pstdev(rets) if len(rets) > 1 else 0.0
    neg = [r for r in rets if r < 0]
    dsd = math.sqrt(sum(r * r for r in neg) / len(rets)) if rets else 0.0
    pnl = [t.net_pnl for t in res.trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p <= 0]
    total = eq[-1] / res.initial_equity - 1
    years = len(rets) / TRADING_DAYS
    return {
        "days": len(rets),
        "trades": len(pnl),
        "total_return": total,
        "cagr": (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else None,
        "sharpe": mean(rets) / sd * math.sqrt(TRADING_DAYS) if sd > 0 else None,
        **interval(rets),
        "sortino": mean(rets) / dsd * math.sqrt(TRADING_DAYS) if dsd > 0 else None,
        "psr": probabilistic_sharpe(rets),
        "dsr": deflated_sharpe(rets, n_trials),
        "n_trials": n_trials,
        "max_drawdown": max_drawdown([res.initial_equity] + eq),
        "win_rate": len(wins) / len(pnl) if pnl else None,
        "profit_factor": sum(wins) / -sum(losses) if losses and sum(losses) < 0 else None,
        "avg_trade": mean(pnl) if pnl else None,
        "avg_r": mean(t.r_multiple for t in res.trades) if res.trades else None,
        "fees": sum(t.fees for t in res.trades),
        "exit_reasons": _count(t.exit_reason for t in res.trades),
        "rejections": dict(res.rejections),
        "delayed_fills": getattr(res, "delayed_fills", 0),
        "partial_fills": getattr(res, "partial_fills", 0),
        "forced_exits": getattr(res, "forced_exits", 0),
        "unknown_volume_fills": getattr(res, "unknown_volume_fills", 0),
        "halted": res.halted,
        "intrabar_halts": getattr(res, "intrabar_halts", 0),
        "borrow": getattr(res, "borrow", 0.0),
        "unreal_fills": res.unreal() if hasattr(res, "unreal") else None,
        "assumed": getattr(res, "assumed", {}),
    }


def _count(items) -> dict:
    out: dict = {}
    for k in items:
        out[k] = out.get(k, 0) + 1
    return out
