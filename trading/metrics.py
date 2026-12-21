"""Performance metrics computed from a backtest Result."""

from __future__ import annotations

import math
from statistics import mean, pstdev

TRADING_DAYS = 252


def _norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def daily_returns(equity_curve, initial_equity: float) -> list[float]:
    closes: dict = {}
    for ts, eq in equity_curve:
        closes[ts.date()] = eq
    out, prev = [], initial_equity
    for eq in closes.values():
        out.append(eq / prev - 1)
        prev = eq
    return out


def max_drawdown(values: list[float]) -> float:
    peak, mdd = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak if peak > 0 else 0.0)
    return mdd


def probabilistic_sharpe(rets: list[float], benchmark_sr: float = 0.0) -> float | None:
    """Probability that the true per-period Sharpe exceeds ``benchmark_sr``
    (Bailey and Lopez de Prado), adjusting for skew and fat tails."""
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
    return _norm_cdf((sr - benchmark_sr) * math.sqrt(n - 1) / math.sqrt(denom))


def summarize(res) -> dict:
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
        "sortino": mean(rets) / dsd * math.sqrt(TRADING_DAYS) if dsd > 0 else None,
        "psr": probabilistic_sharpe(rets),
        "max_drawdown": max_drawdown([res.initial_equity] + eq),
        "win_rate": len(wins) / len(pnl) if pnl else None,
        "profit_factor": sum(wins) / -sum(losses) if losses and sum(losses) < 0 else None,
        "avg_trade": mean(pnl) if pnl else None,
        "avg_r": mean(t.r_multiple for t in res.trades) if res.trades else None,
        "fees": sum(t.fees for t in res.trades),
        "exit_reasons": _count(t.exit_reason for t in res.trades),
        "rejections": dict(res.rejections),
        "halted": res.halted,
    }


def _count(items) -> dict:
    out: dict = {}
    for k in items:
        out[k] = out.get(k, 0) + 1
    return out
