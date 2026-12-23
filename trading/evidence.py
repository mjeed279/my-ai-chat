"""One evidence report for every strategy, with a verdict nobody can edit (R3).

It reads a record of results, recomputes everything it can from the raw daily returns and
trades, and compares it with the acceptance criteria agreed by the owner, ChatGPT and Claude
(room thread plan-16). It never runs a strategy and never looks at prices.

Rules:
- A criterion without evidence FAILS as ``missing``. Nothing is assumed to be fine.
- Numbers claimed by the record are recomputed; a difference fails the record itself.
- Three verdicts, never derived from one another: profitability, engineering, and real money.
  This report never grants the third.

    python -m trading.evidence --record trading/prereg/qqq-2016-2023.result.json --equity 100000 --out report.json

A record is the result file of a registered run (``daily_returns.values``, ``trades``, ``main``,
``stressed_costs_x2``), plus, once they exist: ``timing`` {bps_per_side, mean_daily_bps} or
{included: true}, ``recomputed_by`` {agent, agrees, evidence}, ``portfolio`` {daily, trades,
strategies}, ``paper`` {daily, trades, strategies, duplicate_orders, risk_breaches,
unprotected_s} and ``match`` {signals, unexplained, cost_gap_ok}.
"""

from __future__ import annotations

import argparse
import json
import math

import numpy as np

from .confirm import bootstrap
from .metrics import deflated_sharpe, max_drawdown
from .research import trials_total
from .sizing import draw_index

YEAR = 252
LIMITS = {"dsr": 0.95, "sharpe": 1.5, "profit_factor": 1.5, "drawdown": 0.05, "sessions": 90, "trades": 500,
          "trades_per_strategy": 200, "timing_bps": 2.0, "unprotected_s": 5.0}
BOOT = {"block": 10, "draws": 10_000, "seed": 20261222}


def ratios(daily: list[float], pnl: list[float]) -> dict:
    """The fixed definitions. Sharpe: mean / population standard deviation of the daily net
    returns x sqrt(252), sessions without trades as 0, risk-free 0. Profit factor: net dollars."""
    x = np.asarray(daily, float)
    if not len(x) or not np.isfinite(x).all() or not np.isfinite(np.asarray(pnl, float)).all():
        raise ValueError("daily returns or trades are missing or not numbers")
    win, loss, sd = sum(p for p in pnl if p > 0), -sum(p for p in pnl if p <= 0), float(x.std())
    curve = np.cumprod(1 + x)
    return {"sessions": len(x), "trades": len(pnl), "mean_daily_bps": float(x.mean() * 1e4),
            "sharpe": float(x.mean() / sd * math.sqrt(YEAR)) if sd > 0 else None, "total_return": float(curve[-1] - 1),
            "max_drawdown": max_drawdown([1.0, *map(float, curve)]), "profit_factor": win / loss if loss > 0 else None,
            "net_pnl": float(sum(pnl))}


def without_best(pnl: list[float], share: float) -> dict:
    n = math.ceil(share * len(pnl))
    return {"removed": n, "net_pnl_left": float(sum(sorted(pnl, reverse=True)[n:]))}


def drawdown_paths(daily: list[float], years=(1, 5), paths: int = 2000, limits=(0.05, 0.10)) -> dict:
    """Monte Carlo: how often a future drawn from these days (blocks of sessions) falls that far.
    It cannot contain a day worse than those already seen."""
    x, out = np.asarray(daily, float), {}
    for y in years:
        idx = draw_index(len(x), paths, y * YEAR, BOOT["block"], BOOT["seed"])
        curve = np.cumprod(1 + x[idx], axis=1)
        peak = np.maximum(np.maximum.accumulate(curve, axis=1), 1.0)
        dd = (1 - curve / peak).max(axis=1)
        out[f"{y}y"] = {"median": float(np.median(dd)), "p95": float(np.quantile(dd, .95)),
                        **{f"P(>{int(v * 100)}%)": float((dd > v).mean()) for v in limits},
                        "P(loss)": float((curve[:, -1] < 1).mean())}
    return out


def consistent(values: dict[str, float | None], trades: list, equity: float, tol: float = 2e-6, compounding: bool = True) -> list[str]:
    """Rebuilds every daily return from the raw trades. Empty when they tell the same story.
    ``compounding`` False: every session starts with the same equity."""
    by, bad, eq = {}, [], equity
    for t in trades:
        by[t[0][:10]] = by.get(t[0][:10], 0.0) + t[6]
    for d in sorted(values):
        if values[d] is None:
            if by.get(d):
                bad.append(f"{d}: trades on an excluded session")
            continue
        if abs(by.get(d, 0.0) / eq - values[d]) > tol:
            bad.append(f"{d}: trades give {by.get(d, 0.0) / eq:.6f}, record says {values[d]:.6f}")
        eq *= 1 + values[d] if compounding else 1
    bad += [f"{d}: trades outside the record" for d in sorted(set(by) - set(values))]
    return bad


def gate(value, ok: bool | None, need: str) -> dict:
    return {"value": value, "need": need, "result": "missing" if ok is None else "pass" if ok else "fail"}


def profitability(rec: dict, equity: float, n_trials: int) -> dict:
    values = rec["daily_returns"]["values"]
    daily, pnl = [v for d, v in sorted(values.items()) if v is not None], [t[6] for t in rec["trades"]]
    m, b = ratios(daily, pnl), bootstrap(np.asarray(daily), **BOOT)
    dsr, best = deflated_sharpe(daily, n_trials), without_best(pnl, .01)
    stress, timing, by = rec.get("stressed_costs_x2"), rec.get("timing"), rec.get("recomputed_by")
    wrong = consistent(values, rec["trades"], equity, compounding=rec.get("equity_basis") != "constant")
    claims = {k: rec["main"][k] for k in ("sessions", "trades", "mean_daily_bps", "sharpe", "total_return", "max_drawdown", "profit_factor")
              if rec.get("main", {}).get(k) is not None}
    wrong += [f"{k}: recomputed {m[k]:.5f}, record says {v}" for k, v in claims.items()
              if abs(m[k] - v) > .5 * 10 ** -(len(str(v).split(".")[1]) if "." in str(v) else 0) + 1e-9]
    g = {
        "record_agrees_with_its_trades": gate(wrong[:5], not wrong, "every day and every headline number rebuilt from raw trades"),
        "daily_mean_p05": gate(b["mean_daily_bps_p05"], b["mean_daily_bps_p05"] > 0, "> 0 bps, block bootstrap"),
        "deflated_sharpe": gate(dsr, None if dsr is None else dsr >= LIMITS["dsr"], f">= {LIMITS['dsr']} over {n_trials} trials"),
        "without_best_1pct": gate(best, best["net_pnl_left"] > 0, "> 0 dollars"),
        "doubled_costs": gate(stress and stress["mean_daily_bps"], None if not stress else stress["mean_daily_bps"] > 0, "> 0 bps"),
        "timing_cost": gate(timing, None if not timing else True if timing.get("included") is True else
                            timing["bps_per_side"] >= LIMITS["timing_bps"] and timing["mean_daily_bps"] > 0,
                            f"> 0 bps at >= {LIMITS['timing_bps']} bps a side, or already inside a quote-level engine"),
        "drawdown": gate(m["max_drawdown"], m["max_drawdown"] < LIMITS["drawdown"], f"< {LIMITS['drawdown']:.0%}"),
        "independent_recomputation": gate(by, None if not by else by.get("agrees") is True and by.get("agent") not in (None, rec.get("developer", "claude"))
                                          and bool(by.get("evidence")), "by the other agent, own code, with evidence"),
    }
    p = rec.get("portfolio")
    q = ratios(p["daily"], p["trades"]) if p else None
    g["portfolio_sharpe"] = gate(q and q["sharpe"], None if not q or q["sharpe"] is None else q["sharpe"] >= LIMITS["sharpe"], f">= {LIMITS['sharpe']} out of sample")
    g["portfolio_profit_factor"] = gate(q and q["profit_factor"], None if not q or q["profit_factor"] is None else q["profit_factor"] >= LIMITS["profit_factor"],
                                        f">= {LIMITS['profit_factor']} out of sample")
    years = {}
    for d, v in sorted(values.items()):
        if v is not None:
            years.setdefault(d[:4], []).append(v)
    return {"gates": g, "measured": {**m, **{k: float(v) for k, v in b.items()}},
            "described": {"by_year_return": {y: float(np.prod(1 + np.asarray(v)) - 1) for y, v in years.items()},
                          "without_best_5pct": without_best(pnl, .05), "drawdown_paths": drawdown_paths(daily)}}


def paper(rec: dict) -> dict:
    p, k = rec.get("paper"), rec.get("match")
    if not p:
        return {n: gate(None, None, w) for n, w in (("sessions", f">= {LIMITS['sessions']}"), ("trades", f">= {LIMITS['trades']}"), ("match", "every signal explained"))}
    m = ratios(p["daily"], p["trades"])
    few = min(p["strategies"].values(), default=0)
    gaps = p.get("unprotected_s") or []
    bad = any(not isinstance(x, (int, float)) or not math.isfinite(x) for x in gaps)
    longest = math.inf if bad else max(gaps, default=None)      # protection that could not be verified is not protection
    zero = lambda n: gate(p.get(n), None if p.get(n) is None else p[n] == 0, "0")  # noqa: E731
    return {"sessions": gate(m["sessions"], m["sessions"] >= LIMITS["sessions"], f">= {LIMITS['sessions']}"),
            "trades": gate(m["trades"], m["trades"] >= LIMITS["trades"], f">= {LIMITS['trades']}"),
            "trades_per_strategy": gate(p["strategies"], few >= LIMITS["trades_per_strategy"], f">= {LIMITS['trades_per_strategy']} each"),
            "sharpe": gate(m["sharpe"], None if m["sharpe"] is None else m["sharpe"] >= LIMITS["sharpe"], f">= {LIMITS['sharpe']}"),
            "profit_factor": gate(m["profit_factor"], None if m["profit_factor"] is None else m["profit_factor"] >= LIMITS["profit_factor"], f">= {LIMITS['profit_factor']}"),
            "drawdown": gate(m["max_drawdown"], m["max_drawdown"] < LIMITS["drawdown"], f"< {LIMITS['drawdown']:.0%}"),
            "duplicate_orders": zero("duplicate_orders"), "risk_breaches": zero("risk_breaches"),
            "unprotected": gate(longest, None if longest is None else longest <= LIMITS["unprotected_s"],
                                f"longest <= {LIMITS['unprotected_s']} s, every position measured from its first partial fill"),
            "match": gate(k, None if not k else k.get("unexplained") == 0 and k.get("cost_gap_ok") is True, "every signal explained, cost gap inside the calibration")}


def verdict(gates: dict) -> str:
    r = {g["result"] for g in gates.values()}
    return "not_met" if "fail" in r else "incomplete" if "missing" in r else "met"


def evaluate(rec: dict, equity: float, n_trials: int | None = None) -> dict:
    n = trials_total() if n_trials is None else n_trials
    e, p = profitability(rec, equity, n), paper(rec)
    return {"id": rec["id"], "limits": LIMITS, "profitability": {"verdict": verdict(e["gates"]), **e},
            "paper": {"verdict": verdict(p), "gates": p},
            "engineering": {"verdict": "not_judged_here", "note": "see the safety tasks E1-E5 and S0-S1; a profit never stands in for them"},
            "real_money": {"verdict": "not_granted", "note": "only the owner, in a separate decision"}}


def report(r: dict) -> str:
    out = [f"{r['id']}: profitability {r['profitability']['verdict'].upper()}, paper {r['paper']['verdict'].upper()}, real money NOT GRANTED"]
    for part in ("profitability", "paper"):
        out.append(f"\n{part}")
        for k, g in r[part]["gates"].items():
            v = g["value"]
            out.append(f"  {g['result']:<8}{k:<32}{f'{v:.4f}' if isinstance(v, float) else v}   (need {g['need']})")
    d = r["profitability"]["described"]
    out += ["\ndescribed, not judged", f"  by year: { {k: round(v, 4) for k, v in d['by_year_return'].items()} }",
            f"  without the best 5%: {d['without_best_5pct']}", *(f"  drawdown {k}: { {a: round(b, 3) for a, b in v.items()} }" for k, v in d["drawdown_paths"].items())]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", required=True)
    ap.add_argument("--add", help="JSON object with the later evidence (timing, recomputed_by, portfolio, paper, match)")
    ap.add_argument("--equity", type=float, required=True)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    with open(a.record, encoding="utf-8") as f:
        rec = json.load(f)
    if a.add:
        with open(a.add, encoding="utf-8") as f:
            more = json.load(f)
        if set(more) - {"timing", "recomputed_by", "portfolio", "paper", "match"}:
            raise SystemExit("--add may only add later evidence, never replace the registered result")
        rec |= more
    r = evaluate(rec, a.equity)
    print(report(r))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, default=float)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
