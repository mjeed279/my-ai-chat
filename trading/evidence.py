"""One evidence report for every strategy, with a verdict nobody can edit (R3).

It reads a record of results, recomputes everything it can from the raw daily returns and
trades, and compares it with the acceptance criteria agreed by the owner, ChatGPT and Claude
(room thread plan-16). It never runs a strategy and never looks at prices.

Rules:
- A criterion without evidence FAILS as ``missing``. Nothing is assumed to be fine.
- An attached number never opens a gate. Doubled costs, timing and the portfolio are rebuilt
  here from trades and fills; an attached figure can only add a contradiction, which fails.
- The period and the excluded sessions come from ``PERIODS`` below, never from the record. Every
  exchange session of the period must be there: a missing day fails, whoever removed it.
- Three verdicts, never derived from one another: profitability, engineering, and real money.
  This report never grants the third.
- What it cannot prove: that the raw fills themselves are true. That is what the other agent's
  recomputation from the source data is for, and ``recomputed_by`` is its word, not a proof.

    python -m trading.evidence --record trading/prereg/qqq-2016-2023.result.json --equity 100000 --out report.json

A record is the result file of a registered run (``daily_returns.values``, ``trades``, ``main``),
plus ``fills``: one entry per trade {entry, exit: [[seconds, shares, price, half spread]],
entry_from, exit_from: the moment each decision was made}, and ``variants`` {name: record} when
the registration judges the same trades under more than one assumption. Later evidence: ``recomputed_by`` {agent, evidence,
numbers, variants: {name: numbers}}, ``portfolio`` {members: [{weight, record}]} (the record itself is "self"), ``paper``
{daily, trades, strategies, duplicate_orders, risk_breaches, unprotected_s} and ``match``
{signals, unexplained, cost_gap_ok}.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, timedelta

import numpy as np

from .confirm import bootstrap
from .metrics import deflated_sharpe, max_drawdown
from .research import trials_total
from .sizing import draw_index

YEAR = 252
LIMITS = {"dsr": 0.95, "sharpe": 1.5, "profit_factor": 1.5, "drawdown": 0.05, "sessions": 90, "trades": 500,
          "trades_per_strategy": 200, "timing_bps": 2.0, "unprotected_s": 5.0}
REACTION_S, SLIP = 1.0, 1e-4      # the least delay from a decision to a fill, and the slippage a side
REVIEWERS = ("chatgpt",)
PREREG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prereg")
# The judged sessions of each registration, and those its own data rule excluded before the result.
PERIODS = {"qqq-2016-2023": {"first": "2016-02-02", "last": "2023-12-29", "excluded": ("2016-02-22",)},
           **{f"stocks-in-play:{v}": {"first": "2024-01-02", "last": "2026-12-21", "variants": ("quiet",)} for v in "BC"}}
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


def expected_sessions(period: dict) -> list[str]:
    """Every session of the exchange in the registered period, from the calendar in the repository."""
    with open(os.path.join(PREREG, "nyse-2016-2026.json"), encoding="utf-8") as f:
        off = set(json.load(f)["holidays"]) | set(period.get("excluded", ()))
    d, last, out = date.fromisoformat(period["first"]), date.fromisoformat(period["last"]), []
    while d <= last:
        if d.weekday() < 5 and d.isoformat() not in off:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def session_gaps(rec: dict) -> list[str] | None:
    """What separates the record's days from the registered ones; None when nothing is registered."""
    period = PERIODS.get(rec.get("id"))
    if period is None:
        return None
    want, have = set(expected_sessions(period)), {d for d, v in rec["daily_returns"]["values"].items() if v is not None}
    return [f"{d}: no result" for d in sorted(want - have)] + [f"{d}: not a registered session" for d in sorted(have - want)]


def equity_on(values: dict, equity: float, compounding: bool) -> dict[str, float]:
    out, eq = {}, equity
    for d in sorted(values):
        out[d] = eq
        eq *= 1 + (values[d] or 0.0) if compounding else 1
    return out


def daily_after(rec: dict, equity: float, extra: list[float]) -> float:
    """Mean daily bps once ``extra`` dollars are taken from each trade."""
    values, by = rec["daily_returns"]["values"], {}
    eq = equity_on(values, equity, rec.get("equity_basis") != "constant")
    for t, x in zip(rec["trades"], extra):
        by[t[0][:10]] = by.get(t[0][:10], 0.0) + x
    return float(np.mean([v - by.get(d, 0.0) / eq[d] for d, v in values.items() if v is not None]) * 1e4)


def sale_fee(table: dict, day: str, lots) -> float:
    if table.get("verified") is not True or day > table["verified_through"]:
        raise ValueError(f"no verified fees for {day}")
    sec, taf = (max(x for x in table[k] if x[0] <= day)[1] for k in ("sec_usd_per_million", "taf_per_share"))
    return sum(n * p * sec / 1e6 + n * taf for _, n, p, _ in lots)


def from_fills(rec: dict, table: dict | None) -> tuple[list[float] | None, list[str], bool]:
    """(what doubled costs would take from each trade, contradictions, every fill late enough).
    None without fills, or without the verified fee table."""
    fills = rec.get("fills")
    if not fills or table is None:
        return None, [], False
    if len(fills) != len(rec["trades"]):
        return None, [f"{len(fills)} fills for {len(rec['trades'])} trades"], False
    out, bad, late = [], [], True
    for i, (t, f) in enumerate(zip(rec["trades"], fills)):
        side, (a, b) = t[2], (f["entry"], f["exit"])
        if not a or not b or any(not math.isfinite(v) for x in a + b for v in x) or any(n <= 0 or p < 0 or h < 0 for _, n, p, h in a + b):
            bad.append(f"trade {i}: a fill that cannot exist")
            continue
        fee = sale_fee(table, t[0][:10], b if side > 0 else a)
        pnl = side * (sum(n * p for _, n, p, _ in b) - sum(n * p for _, n, p, _ in a)) - fee
        if sum(x[1] for x in a) != t[3] or sum(x[1] for x in b) != t[3] or abs(pnl - t[6]) > .02 + 1e-6 * t[3] * len(a + b):
            bad.append(f"trade {i}: fills give {pnl:.2f}, record says {t[6]:.2f}")
        out.append(sum(n * (h + p * SLIP) for _, n, p, h in a + b) + fee)
        late &= all(min(x[0] for x in lots) >= f.get(k, math.inf) + REACTION_S - 1e-6 for lots, k in ((a, "entry_from"), (b, "exit_from")))
    return (None if bad else out), bad, late


def fee_table() -> dict | None:
    path = os.path.join(PREREG, "fees.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def problems(rec: dict, equity: float, table: dict | None) -> list[str]:
    return consistent(rec["daily_returns"]["values"], rec["trades"], equity, compounding=rec.get("equity_basis") != "constant") + from_fills(rec, table)[1]


def portfolio(rec: dict, equity: float, table: dict | None) -> tuple[dict | None, list[str]]:
    """The book rebuilt from its members' own records. Weights are shares of equity, at most 1 together."""
    p = rec.get("portfolio")
    if not p:
        return None, []
    members = p.get("members")
    if not members:
        return None, ["a portfolio without its members' records"]
    if not all(m["weight"] > 0 for m in members) or sum(m["weight"] for m in members) > 1 + 1e-9:
        return None, ["weights that are not positive or need leverage"]
    recs, bad = [rec if m["record"] == "self" else m["record"] for m in members], []
    if len({r["id"] for r in recs}) != len(recs):
        bad.append("a member counted twice")
    for r in recs:
        gaps = session_gaps(r)
        bad += [f"{r['id']}: {x}" for x in ((["nothing registered"] if gaps is None else gaps) + problems(r, equity, table))[:3]]
    days = [sorted(d for d, v in r["daily_returns"]["values"].items() if v is not None) for r in recs]
    if any(d != days[0] for d in days):
        bad.append("members with different sessions")
    if bad:
        return None, bad
    daily = [sum(m["weight"] * r["daily_returns"]["values"][d] for m, r in zip(members, recs)) for d in days[0]]
    return ratios(daily, [m["weight"] * t[6] for m, r in zip(members, recs) for t in r["trades"]]), []


def recomputed(by: dict | None, m: dict, developer: str) -> tuple[object, bool | None]:
    """The other agent's own numbers against ours. ``agrees`` is worked out here, not read."""
    if not by:
        return by, None
    n, keys = by.get("numbers") or {}, ("sessions", "trades", "mean_daily_bps", "sharpe", "profit_factor", "max_drawdown", "net_pnl")
    wrong = [k for k in keys if not isinstance(n.get(k), (int, float)) or m[k] is None or abs(n[k] - m[k]) > 1e-3 * max(1e-6, abs(m[k]))]
    return {**by, "differs": wrong}, not wrong and by.get("agent") in REVIEWERS and by["agent"] != developer and str(by.get("evidence", "")).startswith("https://")


def profitability(rec: dict, equity: float, n_trials: int) -> dict:
    values, table = rec["daily_returns"]["values"], fee_table()
    daily, pnl = [v for d, v in sorted(values.items()) if v is not None], [t[6] for t in rec["trades"]]
    m, b = ratios(daily, pnl), bootstrap(np.asarray(daily), **BOOT)
    dsr, best, gaps = deflated_sharpe(daily, n_trials), without_best(pnl, .01), session_gaps(rec)
    extra, _, late = from_fills(rec, table)
    wrong = problems(rec, equity, table)
    claims = {k: rec["main"][k] for k in ("sessions", "trades", "mean_daily_bps", "sharpe", "total_return", "max_drawdown", "profit_factor")
              if rec.get("main", {}).get(k) is not None}
    wrong += [f"{k}: recomputed {m[k]:.5f}, record says {v}" for k, v in claims.items()
              if abs(m[k] - v) > .5 * 10 ** -(len(str(v).split(".")[1]) if "." in str(v) else 0) + 1e-9]
    stress = None if extra is None else daily_after(rec, equity, extra)
    claimed = (rec.get("stressed_costs_x2") or {}).get("mean_daily_bps")
    if stress is not None and claimed is not None and abs(stress - claimed) > .01 + 1e-3 * abs(stress):
        wrong.append(f"doubled costs: recomputed {stress:.4f} bps, record says {claimed}")
    slow = daily_after(rec, equity, [LIMITS["timing_bps"] * 1e-4 * t[3] * (t[4] + t[5]) for t in rec["trades"]])
    said = (rec.get("timing") or {}).get("mean_daily_bps")      # a measured delay may only lower our estimate
    slow = slow if said is None else min(slow, said)
    book, book_wrong = portfolio(rec, equity, table)
    by, same = recomputed(rec.get("recomputed_by"), m, rec.get("developer", "claude"))
    g = {
        "every_registered_session": gate(gaps if gaps is None else gaps[:5], None if gaps is None else not gaps, "every exchange session of the registered period"),
        "record_agrees_with_its_trades": gate(wrong[:5], not wrong, "every day and every headline number rebuilt from raw trades"),
        "daily_mean_p05": gate(b["mean_daily_bps_p05"], b["mean_daily_bps_p05"] > 0, "> 0 bps, block bootstrap"),
        "deflated_sharpe": gate(dsr, None if dsr is None else dsr >= LIMITS["dsr"], f">= {LIMITS['dsr']} over {n_trials} trials"),
        "without_best_1pct": gate(best, best["net_pnl_left"] > 0, "> 0 dollars"),
        "doubled_costs": gate(stress, None if stress is None else stress > 0, "> 0 bps, rebuilt from fills"),
        "timing_cost": gate("inside the fills" if extra is not None and late else slow, extra is not None and late or slow > 0,
                            f"> 0 bps after {LIMITS['timing_bps']} bps a side, or every fill at least {REACTION_S} s after its decision"),
        "drawdown": gate(m["max_drawdown"], m["max_drawdown"] < LIMITS["drawdown"], f"< {LIMITS['drawdown']:.0%}"),
        "independent_recomputation": gate(by, same, "the other agent's own numbers, equal to ours, with evidence"),
    }
    for k, name in (("sharpe", "portfolio_sharpe"), ("profit_factor", "portfolio_profit_factor")):
        v = book and book[k]
        g[name] = gate(book_wrong[:5] or v, False if book_wrong else None if v is None else v >= LIMITS[k], f">= {LIMITS[k]} out of sample, rebuilt from the members")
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


def variant_gates(rec: dict, equity: float, n_trials: int) -> dict:
    """The same trades under each other assumption the registration names. Every gate must pass
    under all of them, so nobody can pick the better one afterwards. One that is absent is missing."""
    out, by = {}, rec.get("recomputed_by") or {}
    for name in PERIODS.get(rec.get("id"), {}).get("variants", ()):
        v = (rec.get("variants") or {}).get(name)
        if v is None:
            out[f"also_{name}"] = gate(None, None, "every gate again under this assumption")
            continue
        v = {**v, "id": rec["id"], "developer": rec.get("developer", "claude"), "portfolio": rec.get("portfolio"),
             "recomputed_by": {**by, "numbers": (by.get("variants") or {}).get(name)} if by else None}
        g = profitability(v, equity, n_trials)["gates"]
        what = verdict(g)
        out[f"also_{name}"] = gate({k: x["result"] for k, x in g.items() if x["result"] != "pass"}, None if what == "incomplete" else what == "met", "every gate again under this assumption")
    return out


def evaluate(rec: dict, equity: float, n_trials: int | None = None) -> dict:
    n = trials_total() if n_trials is None else n_trials
    e, p = profitability(rec, equity, n), paper(rec)
    e["gates"] |= variant_gates(rec, equity, n)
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
