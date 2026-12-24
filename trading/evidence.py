"""One evidence report for every strategy, with a verdict nobody can edit (R3).

It reads a record of results, recomputes everything it can from the raw daily returns and
trades, and compares it with the acceptance criteria agreed by the owner, ChatGPT and Claude
(room thread plan-16). It never runs a strategy and never looks at prices.

Rules:
- A criterion without evidence FAILS as ``missing``. Nothing is assumed to be fine.
- Every number read from a record is a finite real number; anything else (NaN, Infinity, true, text)
  is refused at the door (``Invalid``) or fails its gate. It never compares its way past a limit.
- An attached number never opens a gate. Doubled costs, timing, the portfolio, the paper trades and all
  counts are rebuilt here from raw rows; an attached figure can only add a contradiction, which fails.
- The period, the excluded sessions and the lock come from ``PERIODS`` below, never from the record. Every
  exchange session of the period must be there: a missing day fails, whoever removed it.
- A result names the sha256 of its lock, code, data and approval. Without them it is ``missing``; when one is
  not the lock's it fails.
- Three verdicts, never derived from one another: profitability, engineering, and real money.
  This report never grants the third.
- What it cannot prove: that the raw rows themselves are true. ``basis`` says of each gate whether it was
  ``computed`` here or rests on somebody's ``word``. The other agent's recomputation is such a word: it must
  stand in a public comment written by its own application, name the sha256 of exactly this record, and
  its numbers must be ours, but that it really started from the source data nobody can see from here.

    python -m trading.evidence --record trading/prereg/qqq-2016-2023.result.json --equity 100000 --out report.json

Exit code: 0 only when profitability and paper are both met, 1 when anything fails or is missing, 2 when the
record is refused. (``--statement`` judges nothing: 0 means only that the line was printed.)

A record is the result file of a registered run (``daily_returns.values``, ``trades``, ``main``,
``equity_basis``, ``lock_sha256``, ``code_sha256``, ``data_sha256``, ``approval`` {comment, sha256}),
plus ``fills``: one entry per trade {entry, exit: [[seconds after 09:30, shares, price, half spread]],
entry_from, exit_from: the moment each decision was made}, and ``variants`` {name: record} when
the registration judges the same trades under more than one assumption. A price of zero exists only as
the exit of a trade whose reason is ``worthless``. Later evidence:
``recomputed_by`` {agent, comment, numbers, variants: {name: numbers}}; the comment holds the line
``RECOMPUTED <id> <statement>`` (``statement`` below);
``portfolio`` {members: [{weight, record}]} (the record itself is "self");
``match`` {signals: [{id, strategy, side, time}], refused: {signal: reason}, orders: [{id, signal, role: entry|exit}],
executions: [{id, order, time, shares, price, mid, half_spread}]};
``paper`` {equity, equity_basis, daily: {day: return}, not_counted: [day], trades: [{id: signal, strategy, pnl}],
protection: {trade: {start, end, no_stop_s}} (trading/exposure.py), risk_breaches: [...]}.
A session or trade that may not count (``not_counted``) still weighs on every ratio.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import numbers
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta

import numpy as np

from . import gate as G
from .alpaca_data import NY
from .confirm import bootstrap
from .metrics import deflated_sharpe, max_drawdown
from .research import trials_total
from .sizing import draw_index

YEAR = 252
LIMITS = {"dsr": 0.95, "sharpe": 1.5, "profit_factor": 1.5, "drawdown": 0.05, "sessions": 90, "trades": 500,
          "trades_per_strategy": 200, "timing_bps": 2.0, "unprotected_s": 5.0}
REACTION_S, SLIP = 1.0, 1e-4      # the least delay from a decision to a fill, and the slippage a side
DEVELOPERS, REVIEWERS = ("claude", "chatgpt"), ("chatgpt",)
BASES = ("compounding", "constant")
WORTHLESS = "worthless"
LATER = ("timing", "recomputed_by", "portfolio", "paper", "match")       # may be added after the registered result
CLAIMS = {"sessions": 0, "trades": 0, "mean_daily_bps": 4, "sharpe": 3, "total_return": 5, "max_drawdown": 5, "profit_factor": 3}     # decimals a headline is rounded to
DAY_S = 86400.0
PREREG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prereg")
# The judged sessions of each registration, and those its own data rule excluded before the result.
PERIODS = {"qqq-2016-2023": {"first": "2016-02-02", "last": "2023-12-29", "excluded": ("2016-02-22",), "equity_basis": "compounding", "lock": "qqq-2016-2023.lock.json"},
           **{f"stocks-in-play:{v}": {"first": "2024-01-02", "last": "2026-12-21", "variants": ("quiet",), "equity_basis": "constant", "lock": "stocks-in-play.lock.json", "registration": "stocks-in-play"} for v in "BC"}}
BOOT = {"block": 10, "draws": 10_000, "seed": 20261222}


class Invalid(ValueError):
    """The record cannot be read as evidence at all. No verdict is given."""


def real(v, where: str) -> float:
    """A finite real number and nothing else: true is not 1, and NaN compares its way past any limit."""
    try:
        if isinstance(v, numbers.Real) and not isinstance(v, bool) and math.isfinite(v):
            return float(v)
    except OverflowError:
        pass
    raise Invalid(f"{where}: {str(v)[:40]!r} is not a finite number")


def is_real(v) -> bool:
    try:
        real(v, "")
        return True
    except Invalid:
        return False


def load(path: str) -> dict:
    """JSON without NaN, Infinity or a key written twice: each would hide what the file says."""
    def once(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise Invalid(f"a key written twice: {[k for k, n in Counter(k for k, _ in pairs).items() if n > 1][:3]}")
        return d

    def never(x):
        raise Invalid(f"{x} is not a number")
    try:
        with open(path, encoding="utf-8") as f:
            r = json.load(f, object_pairs_hook=once, parse_constant=never)
    except json.JSONDecodeError as e:
        raise Invalid(f"{path}: {e}") from None
    if not isinstance(r, dict):
        raise Invalid(f"{path}: not a record")
    return r


def sha(x) -> str:
    """The fingerprint of a value, whatever the order of its keys."""
    try:
        return hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError) as e:
        raise Invalid(f"no fingerprint: {e}") from None


def statement(rec: dict) -> str:
    """What the other agent signs: this very record without the later evidence, and its own numbers."""
    by = rec["recomputed_by"]
    return sha({"record": {k: v for k, v in rec.items() if k not in LATER}, "numbers": by.get("numbers"), "variants": by.get("variants")})


def ratios(daily: list[float], pnl: list[float]) -> dict:
    """The fixed definitions. Sharpe: mean / population standard deviation of the daily net
    returns x sqrt(252) (none when every day is the same: rounding is not risk), sessions without trades as 0, risk-free 0. Profit factor: net dollars."""
    x = np.asarray(daily, float)
    if not len(x) or not np.isfinite(x).all() or not np.isfinite(np.asarray(pnl, float)).all():
        raise Invalid("daily returns or trades are missing or not numbers")
    win, loss, sd = sum(p for p in pnl if p > 0), -sum(p for p in pnl if p <= 0), float(x.std())
    curve = np.cumprod(1 + x)
    return {"sessions": len(x), "trades": len(pnl), "mean_daily_bps": float(x.mean() * 1e4),
            "sharpe": float(x.mean() / sd * math.sqrt(YEAR)) if sd > 1e-12 else None, "total_return": float(curve[-1] - 1),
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
        if values[d] <= -1:                                     # nothing is left to divide by, or to trade with
            bad.append(f"{d}: a return of {values[d]:.0%}: the capital was gone")
            break
        if abs(by.get(d, 0.0) / eq - values[d]) > tol:
            bad.append(f"{d}: trades give {by.get(d, 0.0) / eq:.6f}, record says {values[d]:.6f}")
        eq *= 1 + values[d] if compounding else 1
    bad += [f"{d}: trades outside the record" for d in sorted(set(by) - set(values))]
    return bad


def gate(value, ok: bool | None, need: str, basis: str = "computed") -> dict:
    return {"value": value, "need": need, "result": "missing" if ok is None else "pass" if ok else "fail", "basis": basis}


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


def calendar_end() -> str:
    """The last day the calendar in the repository can speak for."""
    with open(os.path.join(PREREG, "nyse-2016-2026.json"), encoding="utf-8") as f:
        return max(json.load(f)["holidays"])[:4] + "-12-31"


def session_gaps(rec: dict) -> list[str] | None:
    """What separates the record's days from the registered ones; None when nothing is registered."""
    period = PERIODS.get(rec["id"])
    if period is None:
        return None
    want, have = set(expected_sessions(period)), {d for d, v in rec["daily_returns"]["values"].items() if v is not None}
    return [f"{d}: no result" for d in sorted(want - have)] + [f"{d}: not a registered session" for d in sorted(have - want)]


def basis_of(rec: dict):
    return rec.get("equity_basis", PERIODS.get(rec["id"], {}).get("equity_basis"))


def equity_on(values: dict, equity: float, compounding: bool) -> dict[str, float]:
    out, eq = {}, equity
    for d in sorted(values):
        out[d] = eq
        eq = max(0.0, eq * (1 + (values[d] or 0.0))) if compounding else eq
    return out


def daily_after(rec: dict, equity: float, extra: list[float]) -> float:
    """Mean daily bps once ``extra`` dollars are taken from each trade. A day that began without
    capital is a total loss."""
    values, by = rec["daily_returns"]["values"], {}
    eq = equity_on(values, equity, basis_of(rec) != "constant")
    for t, x in zip(rec["trades"], extra):
        by[t[0][:10]] = by.get(t[0][:10], 0.0) + x
    return float(np.mean([v - by.get(d, 0.0) / eq[d] if eq[d] > 0 else -1.0 for d, v in values.items() if v is not None]) * 1e4)


def readable(rec: dict) -> None:
    """The parts every figure is computed from. Raises ``Invalid``; what it lets through is numbers."""
    if not isinstance(rec, dict) or not isinstance(rec.get("id"), str) or not rec["id"]:
        raise Invalid("a record without an id")
    days = rec.get("daily_returns")
    values = days.get("values") if isinstance(days, dict) else None
    if not isinstance(values, dict) or not values or not isinstance(rec.get("trades"), list) or not rec["trades"]:
        raise Invalid("a record without daily returns or trades")
    for d, v in values.items():
        day(d)
        if v is not None:
            real(v, f"return of {d}")
    for i, t in enumerate(rec["trades"]):
        if not isinstance(t, (list, tuple)) or len(t) != 9:
            raise Invalid(f"trade {i}: not nine fields")
        wall(t[0], f"trade {i}"), wall(t[1], f"trade {i}")
        for j in range(2, 8):
            real(t[j], f"trade {i}, field {j}")
    if not isinstance(rec.get("main", {}), dict) or not isinstance(rec.get("variants") or {}, dict):
        raise Invalid("main or variants is not a table")


def day(s) -> date:
    try:
        if date.fromisoformat(s).isoformat() == s:
            return date.fromisoformat(s)
    except (TypeError, ValueError):
        pass
    raise Invalid(f"{str(s)[:40]!r} is not a day")


def wall(s, where: str) -> datetime:
    """A New York wall-clock time, written without an offset."""
    try:
        t = datetime.fromisoformat(s)
        if t.tzinfo is None and s[10:11] == "T" and s[:10] == t.date().isoformat():
            return t
    except (TypeError, ValueError):
        pass
    raise Invalid(f"{where}: {str(s)[:40]!r} is not a time of the exchange")


def trade_faults(rec: dict) -> list[str]:
    """Trades that cannot have happened, whether or not their fills are there."""
    bad = []
    for i, t in enumerate(rec["trades"]):
        side, n, a, b, pnl = t[2:7]
        if type(side) is not int or side not in (1, -1):
            bad.append(f"trade {i}: side {side!r}")
        elif wall(t[1], "") < wall(t[0], ""):                   # bars cannot tell two moments of one minute apart; fills must
            bad.append(f"trade {i}: left at {t[1]}, before it was entered at {t[0]}")
        elif n <= 0 or a <= 0 or b < 0 or (b == 0) and not (side > 0 and t[8] == WORTHLESS):
            bad.append(f"trade {i}: {n} shares from {a} to {b}")
        elif pnl > side * n * (b - a) + .01 + 1e-4 * n:         # prices are written with four decimals
            bad.append(f"trade {i}: earned {pnl:.2f}, more than its prices give")
    return bad


def oversold(buys, sells) -> bool:
    """``[(time, shares)]``: were shares ever closed that had not been opened by then?"""
    return any(sum(n for u, n in sells if u <= t) > sum(n for u, n in buys if u <= t) + 1e-9 for t, _ in sells)


def sale_fee(table: dict, day: str, lots) -> float:
    if table.get("verified") is not True or not max(table[k][0][0] for k in ("sec_usd_per_million", "taf_per_share")) <= day <= table["verified_through"]:
        raise Invalid(f"no verified fees for {day}")
    sec, taf = (max(x for x in table[k] if x[0] <= day)[1] for k in ("sec_usd_per_million", "taf_per_share"))
    return sum(n * p * sec / 1e6 + n * taf for _, n, p, _ in lots)


def from_fills(rec: dict, table: dict | None) -> tuple[list[float] | None, list[str], bool]:
    """(what doubled costs would take from each trade, contradictions, every fill late enough).
    None without fills, or without the verified fee table."""
    fills = rec.get("fills")
    if fills is None or table is None:
        return None, [], False
    if not isinstance(fills, list) or len(fills) != len(rec["trades"]):
        return None, [f"{len(fills) if isinstance(fills, list) else 'unreadable'} fills for {len(rec['trades'])} trades"], False
    out, bad, late = [], [], True
    timed = any(isinstance(f, dict) and ("entry_from" in f or "exit_from" in f) for f in fills)
    for i, (t, f) in enumerate(zip(rec["trades"], fills)):
        why = fill_faults(t, f, timed)
        if why:
            bad.append(f"trade {i}: {why}")
            continue
        side, (a, b) = t[2], (f["entry"], f["exit"])
        fee = sale_fee(table, t[0][:10], b if side > 0 else a)
        pnl = side * (sum(n * p for _, n, p, _ in b) - sum(n * p for _, n, p, _ in a)) - fee
        if abs(pnl - t[6]) > .02 + 1e-6 * t[3] * len(a + b):
            bad.append(f"trade {i}: fills give {pnl:.2f}, record says {t[6]:.2f}")
        out.append(sum(n * (h + p * SLIP) for _, n, p, h in a + b) + fee)
        late &= timed and all(min(x[0] for x in lots) >= f[k] + REACTION_S - 1e-6 for lots, k in ((a, "entry_from"), (b, "exit_from")))
    return (None if bad else out), bad, late


def fill_faults(t: list, f, timed: bool) -> str:
    """Why these fills are not those of trade ``t``; empty when they are."""
    if not isinstance(f, dict):
        return "no fills"
    a, b = f.get("entry"), f.get("exit")
    for lots in (a, b):
        if not isinstance(lots, list) or not lots or any(not isinstance(x, (list, tuple)) or len(x) != 4 or not all(is_real(v) for v in x) for x in lots):
            return "a fill that is not four numbers"
        if any(x[0] < 0 or x[1] <= 0 or x[2] < 0 or x[3] < 0 or x[3] > x[2] for x in lots) or lots != sorted(lots, key=lambda x: x[0]):
            return "a fill that cannot exist"
        if any(x[2] == 0 for x in lots) and not (lots is b and t[2] > 0 and t[8] == WORTHLESS):
            return "a price of zero that nobody declared worthless"
        if abs(sum(x[1] for x in lots) - t[3]) > 1e-9:
            return "fills do not add up to the shares"
    for lots, stamp, price in ((a, t[0], t[4]), (b, t[1], t[5])):
        if abs(sum(n * p for _, n, p, _ in lots) / t[3] - price) > 1.01e-4:
            return "the average fill is not the price of the trade"
    if b[-1][0] <= a[0][0] or oversold([x[:2] for x in a], [x[:2] for x in b]):
        return "closed shares it did not have yet"
    begin, end = wall(t[0], ""), wall(t[1], "")
    clock = lambda w: w.hour * 3600 + w.minute * 60 + w.second + w.microsecond / 1e6 - 34200  # noqa: E731
    if abs(clock(begin) - a[0][0]) > 1 or abs(clock(end) + DAY_S * (end.date() > begin.date()) - b[-1][0]) > 1:
        return "the times of the trade are not those of its fills"
    if timed:
        if not (is_real(f.get("entry_from")) and is_real(f.get("exit_from"))):
            return "no moment of decision"
        if not (0 <= f["entry_from"] <= a[0][0] <= f["exit_from"] <= b[0][0]):
            return "decided after it was done"
    return ""


def fee_table() -> dict | None:
    path = os.path.join(PREREG, "fees.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def faults(rec: dict, equity: float, table: dict | None) -> tuple[list[float] | None, list[str], bool]:
    """``from_fills``, with every other contradiction inside the raw record."""
    extra, wrong, late = from_fills(rec, table)
    basis = basis_of(rec)
    if basis not in BASES:
        wrong = [f"equity_basis {basis!r}: say {' or '.join(BASES)}", *wrong]
    elif basis != PERIODS.get(rec["id"], {}).get("equity_basis", basis):
        wrong = [f"equity_basis {basis!r} is not the registered one", *wrong]
    return extra, wrong + trade_faults(rec) + consistent(rec["daily_returns"]["values"], rec["trades"], equity, compounding=basis != "constant"), late


def attached(rec: dict, name: str, key: str) -> tuple[float | None, list[str]]:
    """A figure somebody attached: (value, what is wrong with it). It never opens anything."""
    if name not in rec:
        return None, []
    x = rec[name]
    if not isinstance(x, dict) or key in x and not is_real(x[key]):
        return None, [f"{name}: not a number"]
    return x.get(key), []


def headline(main: dict, m: dict) -> list[str]:
    """Each headline against ours, to the decimals it is rounded to. One left out is a fault too."""
    bad = []
    for k, digits in CLAIMS.items():
        v = main.get(k)
        if (v is None) != (m[k] is None) or k not in main:
            bad.append(f"{k}: recomputed {m[k]}, record says {'nothing' if v is None else v}")
        elif v is not None and (not is_real(v) or abs(m[k] - v) > (.5 * 10 ** -digits + 1e-9 if digits else 0)):
            bad.append(f"{k}: recomputed {m[k]:.5f}, record says {str(v)[:40]}")
    return bad


def portfolio(rec: dict, equity: float, n_trials: int) -> tuple[dict | None, list[str]]:
    """The book rebuilt from its members' own records. Weights are shares of equity, at most 1 together.
    Every member must pass its own registered gates: a good book does not carry a strategy that failed."""
    p = rec.get("portfolio")
    if p is None:
        return None, []
    members = p.get("members") if isinstance(p, dict) else None
    if not isinstance(members, list) or not members or not all(isinstance(m, dict) for m in members):
        return None, ["a portfolio without its members' records"]
    if not all(is_real(m.get("weight")) and m["weight"] > 0 for m in members) or sum(m["weight"] for m in members) > 1 + 1e-9:
        return None, ["weights that are not positive or need leverage"]
    if sum(m.get("record") == "self" for m in members) != 1:
        return None, ["the judged record must be a member, once"]
    recs, bad = [rec if m["record"] == "self" else m.get("record") for m in members], []
    for r in (r for r in recs if r is not rec):                 # the judged record stands under its own gates already
        try:
            bad += [f"{r['id']}: its own gate {k}: {g['result']}" for k, g in judged(r, equity, n_trials, book=False)[0].items() if g["result"] != "pass"]
        except ValueError as e:
            bad.append(f"a member that cannot be read: {e}")
    if bad:
        return None, bad
    if len({r["id"] for r in recs}) != len(recs):
        return None, ["a member counted twice"]
    days = [sorted(d for d, v in r["daily_returns"]["values"].items() if v is not None) for r in recs]
    if any(d != days[0] for d in days):
        return None, ["members with different sessions"]
    daily = [sum(m["weight"] * r["daily_returns"]["values"][d] for m, r in zip(members, recs)) for d in days[0]]
    return ratios(daily, [m["weight"] * t[6] for m, r in zip(members, recs) for t in r["trades"]]), []


def bound(rec: dict) -> dict:
    """Is this the result of the locked files? Lock, code and approval are compared with the lock in the
    repository. The data can be compared only when the lock names them: else it is the runner's word."""
    need = "lock, code, data and approval by sha256, equal to the lock's"
    period = PERIODS.get(rec["id"], {})
    path = os.path.join(PREREG, period.get("lock") or "")
    names = ("lock_sha256", "code_sha256", "data_sha256", "approval")
    if not os.path.isfile(path) or any(rec.get(k) is None for k in names):
        return gate([k for k in names if rec.get(k) is None] or "no lock", None, need)
    with open(path, "rb") as f:
        raw = f.read()
    lock, said = json.loads(raw), rec["approval"] if isinstance(rec["approval"], dict) else {}
    ours = {"lock_sha256": hashlib.sha256(raw).hexdigest(), "code_sha256": G.digest_of(lock["sha256"]), "data_sha256": lock.get("data_sha256", rec["data_sha256"])}
    wrong = [k for k in names[:3] if rec[k] != ours[k] or not re.fullmatch("[0-9a-f]{64}", str(rec[k]))]
    if type(said.get("comment")) is not int or said["comment"] != (lock.get("review") or {}).get("comment"):
        wrong.append("approval")
    if wrong:
        return gate(wrong, False, need)
    try:
        body = G.reviewed(lock, period.get("registration", rec["id"]))
    except G.Unread as e:
        return gate(str(e), None, need)
    except G.NotLocked as e:
        return gate(str(e), False, need)
    same = hashlib.sha256(body.encode()).hexdigest() == said.get("sha256")
    return gate("equal" if same else ["approval"], same, need, "computed" if "data_sha256" in lock else "computed; the data: the runner's word")


def signed(rec: dict) -> tuple[bool | None, str]:
    """Did the other agent itself say, in public, that it recomputed exactly this record?"""
    by = rec.get("recomputed_by")
    if by is None:
        return None, "nobody"
    if not isinstance(by, dict) or by.get("agent") not in REVIEWERS or rec.get("developer") not in DEVELOPERS or by["agent"] == rec["developer"]:
        return False, "not by the other agent"
    if type(by.get("comment")) is not int:
        return False, "no comment of its own is named"
    try:
        body = G.written(by["comment"], owner=False)
    except G.Unread as e:
        return None, str(e)
    except G.NotLocked as e:
        return False, str(e)
    try:
        ok = f"RECOMPUTED {rec['id']} {statement(rec)}" in G.lines(body)
    except Invalid as e:                                        # what has no fingerprint was signed by nobody
        return False, str(e)
    return ok, "signed" if ok else "its comment is not about this record and these numbers"


def recomputed(numbers_: dict | None, m: dict, word: tuple[bool | None, str]) -> dict:
    """The other agent's own numbers against ours. ``agrees`` is worked out here, not read."""
    n = numbers_ if isinstance(numbers_, dict) else {}
    near = lambda k: is_real(n.get(k)) and m[k] is not None and abs(n[k] - m[k]) <= (0 if k in ("sessions", "trades") else 1e-3 * max(1e-6, abs(m[k])))  # noqa: E731
    wrong = [k for k in (*CLAIMS, "net_pnl") if not near(k)]
    ok = None if word[1] == "nobody" else False if wrong or word[0] is False else word[0]
    return gate({"comment": word[1], "differs": wrong}, ok, "the other agent's own numbers for this very record, equal to ours", "word")


def own_gates(rec: dict, equity: float, n_trials: int, tie: dict, word: tuple, numbers_: dict | None) -> tuple[dict, dict, dict]:
    """(gates, ratios, bootstrap) of one record, without its portfolio."""
    readable(rec)
    values, table = rec["daily_returns"]["values"], fee_table()
    daily, pnl = [v for d, v in sorted(values.items()) if v is not None], [t[6] for t in rec["trades"]]
    m, b = ratios(daily, pnl), bootstrap(np.asarray(daily, float), **BOOT)
    dsr, best, gaps = deflated_sharpe(daily, n_trials), without_best(pnl, .01), session_gaps(rec)
    extra, wrong, late = faults(rec, equity, table)
    wrong += headline(rec.get("main", {}), m)
    stress = None if extra is None else daily_after(rec, equity, extra)
    claimed, odd = attached(rec, "stressed_costs_x2", "mean_daily_bps")
    wrong += odd
    if stress is not None and claimed is not None and abs(stress - claimed) > .01 + 1e-3 * abs(stress):
        wrong.append(f"doubled costs: recomputed {stress:.4f} bps, record says {claimed}")
    slow = daily_after(rec, equity, [LIMITS["timing_bps"] * 1e-4 * t[3] * (t[4] + t[5]) for t in rec["trades"]])
    said, odd = attached(rec, "timing", "mean_daily_bps")       # a measured delay may only lower our estimate
    wrong += odd
    slow = slow if said is None else min(slow, said)
    inside = extra is not None and late
    return {
        "bound_to_its_lock": tie,
        "every_registered_session": gate(gaps if gaps is None else gaps[:5], None if gaps is None else not gaps, "every exchange session of the registered period"),
        "record_agrees_with_its_trades": gate(wrong[:5], not wrong, "every day and every headline number rebuilt from raw trades"),
        "daily_mean_p05": gate(b["mean_daily_bps_p05"], b["mean_daily_bps_p05"] > 0, "> 0 bps, block bootstrap"),
        "deflated_sharpe": gate(dsr, None if dsr is None else dsr >= LIMITS["dsr"], f">= {LIMITS['dsr']} over {n_trials} trials"),
        "without_best_1pct": gate(best, best["net_pnl_left"] > 0, "> 0 dollars"),
        "doubled_costs": gate(stress, None if stress is None else stress > 0, "> 0 bps, rebuilt from fills"),
        "timing_cost": gate("inside the fills" if inside else slow, not odd and (inside or slow > 0),
                            f"> 0 bps after {LIMITS['timing_bps']} bps a side, or every fill at least {REACTION_S} s after its decision"),
        "drawdown": gate(m["max_drawdown"], m["max_drawdown"] < LIMITS["drawdown"], f"< {LIMITS['drawdown']:.0%}"),
        "independent_recomputation": recomputed(numbers_, m, word),
    }, m, b


def book_gates(rec: dict, equity: float, n_trials: int) -> dict:
    book, wrong = portfolio(rec, equity, n_trials)
    g = {}
    for k, name in (("sharpe", "portfolio_sharpe"), ("profit_factor", "portfolio_profit_factor")):
        v = book and book[k]
        g[name] = gate(wrong[:5] or v, False if wrong else None if v is None else v >= LIMITS[k], f">= {LIMITS[k]} out of sample, rebuilt from members that each pass alone")
    return g


def judged(rec: dict, equity: float, n_trials: int, book: bool) -> tuple[dict, dict, dict]:
    """Every registered gate of one record and of its variants. ``book``: of its portfolio too."""
    readable(rec)
    tie, word, by = bound(rec), signed(rec), rec.get("recomputed_by")
    by = by if isinstance(by, dict) else {}
    g, m, b = own_gates(rec, equity, n_trials, tie, word, by.get("numbers"))
    if book:
        g |= book_gates(rec, equity, n_trials)
    # The same trades under each other assumption the registration names. Every gate must pass under all of
    # them, so nobody can pick the better one afterwards. One that is absent is missing.
    for name in PERIODS.get(rec["id"], {}).get("variants", ()):
        v, need = (rec.get("variants") or {}).get(name), "every gate again under this assumption"
        if v is None:
            g[f"also_{name}"] = gate(None, None, need)
            continue
        if not isinstance(v, dict):
            raise Invalid(f"variant {name}: not a record")
        v = {**v, "id": rec["id"], "portfolio": rec.get("portfolio")}
        said = by.get("variants")
        h = own_gates(v, equity, n_trials, tie, word, said.get(name) if isinstance(said, dict) else None)[0] | (book_gates(v, equity, n_trials) if book else {})
        what = verdict(h)
        g[f"also_{name}"] = gate({k: x["result"] for k, x in h.items() if x["result"] != "pass"}, None if what == "incomplete" else what == "met", need)
    return g, m, b


def profitability(rec: dict, equity: float, n_trials: int) -> dict:
    g, m, b = judged(rec, equity, n_trials, book=True)
    values, years = rec["daily_returns"]["values"], {}
    for d, v in sorted(values.items()):
        if v is not None:
            years.setdefault(d[:4], []).append(v)
    return {"gates": g, "measured": {**m, **{k: float(v) for k, v in b.items()}},
            "described": {"by_year_return": {y: float(np.prod(1 + np.asarray(v)) - 1) for y, v in years.items()},
                          "without_best_5pct": without_best([t[6] for t in rec["trades"]], .05), "drawdown_paths": drawdown_paths([x for v in years.values() for x in v])}}


def moment(s, where: str) -> datetime:
    """A time of the broker, with its offset."""
    try:
        t = datetime.fromisoformat(s)
        if t.tzinfo is not None and len(s) > 10:
            return t
    except (TypeError, ValueError):
        pass
    raise Invalid(f"{where}: {str(s)[:40]!r} is not a time with an offset")


def by_id(rows, what: str, bad: list[str]) -> dict[str, dict]:
    if not isinstance(rows, list):
        raise Invalid(f"{what}: not a list of raw rows")
    out = {}
    for r in rows:
        i = r.get("id") if isinstance(r, dict) else None
        if not isinstance(i, str) or not i:
            raise Invalid(f"{what}: a row without an id")
        if i in out:
            bad.append(f"{what} {i}: twice")
        out[i] = r
    return out


def rebuilt(k: dict, table: dict | None) -> tuple[dict[str, dict], list[str], list[str], list[float]]:
    """Signals -> orders -> executions, id by id: ({signal: position}, unexplained, duplicate orders,
    what each execution cost beyond the modelled half spread and slippage, in bps)."""
    bad, twice = [], []
    if not isinstance(k, dict):
        raise Invalid("match: not lists of ids")
    signals, orders, done = by_id(k.get("signals"), "signal", bad), by_id(k.get("orders"), "order", twice), by_id(k.get("executions"), "execution", twice)
    refused = k.get("refused", {})
    if not signals or not isinstance(refused, dict):
        raise Invalid("match: no signals, or refusals without ids")
    lots, entries, over = {}, Counter(), []
    for i, o in orders.items():
        if o.get("signal") not in signals or o.get("role") not in ("entry", "exit"):
            bad.append(f"order {i}: of no signal")
        elif o["role"] == "entry":
            entries[o["signal"]] += 1
    twice += [f"signal {s}: {n} entry orders" for s, n in entries.items() if n > 1]
    for i, s in signals.items():
        if not isinstance(s.get("strategy"), str) or not s["strategy"] or type(s.get("side")) is not int or s["side"] not in (1, -1):
            raise Invalid(f"signal {i}: no strategy or no side")
        s_at, why = moment(s.get("time"), f"signal {i}"), refused.get(i)
        if (i in refused) == bool(entries[i]) or i in refused and not (isinstance(why, str) and why.strip()):
            bad.append(f"signal {i}: {'refused and ordered' if entries[i] else 'neither ordered nor refused with a reason'}")
        lots[i] = {"side": s["side"], "strategy": s["strategy"], "at": s_at, "entry": [], "exit": []}
    bad += [f"refusal of {i}: no such signal" for i in refused if i not in signals]
    for i, x in done.items():
        o = orders.get(x.get("order"))
        n, p, mid, half = (real(x.get(f), f"execution {i}, {f}") for f in ("shares", "price", "mid", "half_spread"))
        t = moment(x.get("time"), f"execution {i}")
        if n <= 0 or p <= 0 or mid <= 0 or half < 0 or half > mid:
            bad.append(f"execution {i}: it cannot exist")
        elif o is None or o.get("signal") not in lots or o.get("role") not in ("entry", "exit"):
            bad.append(f"execution {i}: of no order")
        else:
            q = lots[o["signal"]]
            q[o["role"]].append((t, n, p, half))
            over.append(((p - mid) * q["side"] * (1 if o["role"] == "entry" else -1) - half) / mid * 1e4 - SLIP * 1e4)
    held = {}
    for i, q in lots.items():
        a, b = sorted(q["entry"]), sorted(q["exit"])
        if not a and not b:
            continue                                            # ordered and never filled
        if not a or not b or abs(sum(x[1] for x in a) - sum(x[1] for x in b)) > 1e-9 or oversold([x[:2] for x in a], [x[:2] for x in b]):
            bad.append(f"signal {i}: its executions do not open and close one position")
        elif a[0][0] < q["at"] or b[-1][0] <= a[0][0]:
            bad.append(f"signal {i}: executed before it was given, or left before it was entered")
        elif table is not None:
            sold = b if q["side"] > 0 else a
            held[i] = {"strategy": q["strategy"], "start": a[0][0], "end": b[-1][0], "day": b[-1][0].astimezone(NY).date().isoformat(),
                       "pnl": q["side"] * (sum(x[1] * x[2] for x in b) - sum(x[1] * x[2] for x in a)) - sale_fee(table, sold[-1][0].astimezone(NY).date().isoformat(), sold)}
    return held, bad, twice, over


PAPER = {"every_session": "every exchange session from the first to the last", "record_agrees_with_its_executions": "every trade and every day rebuilt from executions",
         "sessions": f">= {LIMITS['sessions']}", "trades": f">= {LIMITS['trades']}", "trades_per_strategy": f">= {LIMITS['trades_per_strategy']} each", "sharpe": f">= {LIMITS['sharpe']}",
         "profit_factor": f">= {LIMITS['profit_factor']}", "drawdown": f"< {LIMITS['drawdown']:.0%}", "duplicate_orders": "0", "risk_breaches": "0",
         "unprotected": f"longest <= {LIMITS['unprotected_s']} s, every position measured from its first partial fill",
         "match": "every signal, order and execution explained by id", "cost_gap": f"<= {LIMITS['timing_bps']} bps a side beyond the modelled cost"}


def paper(rec: dict) -> dict:
    """Everything is counted from the rows. They are the paper account's log, not read again from the
    broker here: ``basis`` says so."""
    out = {}

    def put(name, value, ok):
        out[name] = gate(value, ok, PAPER[name], "computed from the attached log")
    try:
        paper_gates(rec, put)
    except (ValueError, TypeError) as e:                        # what cannot be read fails; it is not merely absent
        put("record_agrees_with_its_executions", str(e), False)
    return {k: out.get(k) or gate(None, None, need) for k, need in PAPER.items()}


def paper_gates(rec: dict, put) -> None:
    p, k, table = rec.get("paper"), rec.get("match"), fee_table()
    if p is None:
        return
    if not isinstance(p, dict) or not isinstance(p.get("daily"), dict) or not p["daily"]:
        raise Invalid("paper: no daily returns by day")
    daily = {day(d).isoformat(): real(v, f"paper return of {d}") for d, v in sorted(p["daily"].items())}
    equity, basis, faint, bad = real(p.get("equity"), "paper equity"), p.get("equity_basis"), p.get("not_counted", []), []
    if equity <= 0 or basis not in BASES:
        raise Invalid("paper: no equity, or it does not say how it goes on")
    first, last = min(daily), max(daily)
    if last > calendar_end():
        raise Invalid(f"the exchange calendar in the repository ends on {calendar_end()}")
    gaps = sorted(set(expected_sessions({"first": first, "last": last})) ^ set(daily))
    if not isinstance(faint, list) or any(d not in daily for d in faint):
        raise Invalid("paper: not_counted names no session")
    put("every_session", gaps[:5], not gaps)
    trades = by_id(p.get("trades"), "paper trade", bad)
    pnl = {i: real(t.get("pnl"), f"paper trade {i}") for i, t in trades.items()}
    if "risk_breaches" in p:
        n = p["risk_breaches"]
        put("risk_breaches", len(n) if isinstance(n, list) else "not a list", isinstance(n, list) and not n)
    if k is None:
        return
    held, lost, twice, over = rebuilt(k, table)
    put("duplicate_orders", len(twice), not twice)
    lost += [f"trade {i}: no executions" for i in sorted(set(trades) - set(held))] + [f"position {i}: not among the trades" for i in sorted(set(held) - set(trades))]
    put("match", lost[:5], not lost)
    said = k.get("cost_gap_ok", True)
    gap = float(np.mean(over)) if over else None
    put("cost_gap", gap, None if gap is None else gap <= LIMITS["timing_bps"] and said is True)
    if table is None:
        return
    bad += [f"trade {i}: executions give {held[i]['pnl']:.2f}, record says {pnl[i]:.2f}" for i in held if i in trades and abs(held[i]["pnl"] - pnl[i]) > .02]
    bad += [f"trade {i}: of another strategy" for i in held if i in trades and trades[i].get("strategy") != held[i]["strategy"]]
    bad += consistent(daily, [[h["day"], 0, 0, 0, 0, 0, h["pnl"]] for h in held.values()], equity, compounding=basis == "compounding")
    put("record_agrees_with_its_executions", bad[:5], not bad)
    if not held:
        return
    m = ratios(list(daily.values()), [h["pnl"] for h in held.values()])
    each = Counter({s["strategy"]: 0 for s in k["signals"]})
    each.update(h["strategy"] for h in held.values() if h["day"] not in faint)
    put("sessions", len(daily) - len(set(faint)), len(daily) - len(set(faint)) >= LIMITS["sessions"])
    put("trades", sum(each.values()), sum(each.values()) >= LIMITS["trades"])
    put("trades_per_strategy", dict(each), min(each.values()) >= LIMITS["trades_per_strategy"])
    for name in ("sharpe", "profit_factor"):
        put(name, m[name], None if m[name] is None else m[name] >= LIMITS[name])
    put("drawdown", m["max_drawdown"], m["max_drawdown"] < LIMITS["drawdown"])
    if "protection" in p:
        put("unprotected", *protected(p["protection"], held))


def protected(rows, held: dict[str, dict]) -> tuple[object, bool]:
    """One measurement for each position, over exactly that position's life. One missing is a failure:
    protection that could not be verified is not protection."""
    if not isinstance(rows, dict) or set(rows) != set(held):
        return "not one measurement for each position", False
    worst = 0.0
    for i, h in held.items():
        r = rows[i] if isinstance(rows[i], dict) else {}
        try:
            s, a, b = real(r.get("no_stop_s"), i), moment(r.get("start"), i), moment(r.get("end"), i)
        except Invalid as e:
            return str(e), False
        if s < 0 or s > (h["end"] - h["start"]).total_seconds() + 1 or abs((a - h["start"]).total_seconds()) > .001 or abs((b - h["end"]).total_seconds()) > .001:
            return f"{i}: not measured over the life of the position", False
        worst = max(worst, s)
    return worst, worst <= LIMITS["unprotected_s"]


def verdict(gates: dict) -> str:
    r = {g["result"] for g in gates.values()}
    return "not_met" if "fail" in r else "incomplete" if "missing" in r else "met"


def evaluate(rec: dict, equity: float, n_trials: int | None = None) -> dict:
    """Raises ``Invalid`` for a record that cannot be read."""
    n = trials_total() if n_trials is None else n_trials
    if real(equity, "equity") <= 0 or type(n) is not int or n < 1:
        raise Invalid("no equity, or no number of trials")
    e, p = profitability(rec, equity, n), paper(rec)
    v = verdict(e["gates"]), verdict(p)
    return {"id": rec["id"], "limits": LIMITS, "met": v == ("met", "met"), "profitability": {"verdict": v[0], **e},
            "paper": {"verdict": v[1], "gates": p},
            "engineering": {"verdict": "not_judged_here", "note": "see the safety tasks E1-E5 and S0-S1; a profit never stands in for them"},
            "real_money": {"verdict": "not_granted", "note": "only the owner, in a separate decision"}}


def report(r: dict) -> str:
    out = [f"{r['id']}: profitability {r['profitability']['verdict'].upper()}, paper {r['paper']['verdict'].upper()}, real money NOT GRANTED"]
    for part in ("profitability", "paper"):
        out.append(f"\n{part}")
        for k, g in r[part]["gates"].items():
            v = g["value"]
            out.append(f"  {g['result']:<8}{k:<32}{f'{v:.4f}' if isinstance(v, float) else v}   (need {g['need']}; {g['basis']})")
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
    ap.add_argument("--statement", action="store_true", help="judge nothing: print the line the other agent posts once its numbers are in --add recomputed_by")
    a = ap.parse_args(argv)
    try:
        rec = load(a.record)
        if a.add:
            more = load(a.add)
            if set(more) - set(LATER) or set(more) & set(rec):
                raise Invalid("--add may only add later evidence, never replace what the record says")
            rec |= more
        if a.statement:
            if not isinstance(rec.get("recomputed_by"), dict) or not isinstance(rec["recomputed_by"].get("numbers"), dict):
                raise Invalid("no numbers of the other agent to sign")
            readable(rec)
            print(f"RECOMPUTED {rec['id']} {statement(rec)}")
            return 0
        r = evaluate(rec, a.equity)
    except Invalid as e:
        print(f"REFUSED: {e}")
        return 2
    print(report(r))
    if a.out:
        G.write_json(a.out, r, indent=1)
    return 0 if r["met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
