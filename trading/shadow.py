"""Nightly shadow books and the decision ledger. Read-only: no orders, nothing shared with the
paper runner's process.

After the close, every strategy registered in ``trading/shadow.json`` is replayed on free IEX
minute bars from ``start_date``, each in its own book (own equity, own risk limits). The whole
history is recomputed every night, so no state is stored and any night can be reproduced.

The ledger has one row per entry signal: executed or refused, the exact reason, and the
outcome. A refused signal gets a hypothetical outcome from a separate one-signal replay with
the risk filters off (same strategy, same exits, same costs). Per filter it then shows the
profit missed and the loss avoided. A book holds one position at a time, so a refused signal whose
hypothetical trade overlaps the book's own trade, or one already counted for the same filter, adds
no money: it is counted as ``overlapping``. Hypothetical money never enters a book's result.

This is a REPLAY, not a record of what the bot saw live: IEX history can differ from the bars
that arrived in real time. For the book the paper runner trades, each trade is compared with what
the broker filled: an order id alone proves nothing. Quantity, both prices and the exit's time count.

    python -m trading.shadow --out shadow.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone

from . import public
from .alpaca_data import fetch_bars, to_session_rows
from .backtest import Backtester
from .costs import NBBO, borrow_fee
from .models import Bar
from .paper import EPS, _num, to_local
from .risk import RiskLimits
from .strategies.noise import NoiseBoundaryMomentum
from .strategy import OpeningRangeBreakout, Strategy

NOTE = "Replay after the close on IEX history. Not a record of what the bot saw live."
CONFIG = os.path.join(os.path.dirname(__file__), "shadow.json")
# The books stand beside the paper runner, so the engine judges here as the runner does: loss limits on minute
# closes, IEX's own volume without a share of it, a price five minutes old accepted. The paper account is
# not charged for borrowed shares; what they would cost is said apart (``borrow_not_charged_usd``). The
# research engine's stricter defaults must not change a published night: the fees are the constants of the first one.
AS_LIVE = {"max_participation": 1.0, "max_mark_age": timedelta(minutes=5), "intrabar_limits": False, "joint": 0.0, "borrow_rate": 0.0}
COSTS = replace(NBBO, sec_fee_rate=27.80e-6, taf_per_share=0.000166, taf_max=8.30, dated_fees=False)
MAKERS = {"noise_momentum": lambda short: NoiseBoundaryMomentum(allow_short=short),
          "orb": lambda short: OpeningRangeBreakout(minutes=15, r_target=2.0, allow_short=short)}


class Recorder(Strategy):
    """Passes a strategy through. Entries before ``first_day`` are dropped (warm-up); with
    ``only`` set, every entry but that one (bar time, side) is dropped."""

    def __init__(self, inner: Strategy, first_day: date, only: tuple | None = None):
        self.inner, self.first_day, self.only = inner, first_day, only
        self.name, self.max_signal_age = inner.name, inner.max_signal_age
        self.entries: list = []

    def on_day(self, day):
        self.inner.on_day(day)

    def on_fill(self, signal, qty):
        self.inner.on_fill(signal, qty)

    def on_bar(self, bar, position):
        out = []
        for s in self.inner.on_bar(bar, position) or []:
            if s.side:
                if bar.ts.date() < self.first_day or (self.only and (bar.ts, s.side) != self.only):
                    continue
                self.entries.append((bar, s))
            out.append(s)
        return out


class LedgerBacktester(Backtester):
    """The project's engine, unchanged, noting why each entry was refused."""

    def run(self, bars):
        self.decisions: dict = {}
        return super().run(bars)

    def _enter(self, sig, sig_ts, bar, risk, res):
        before = dict(res.rejections)
        super()._enter(sig, sig_ts, bar, risk, res)
        why = [k for k, v in res.rejections.items() if v > before.get(k, 0)]
        self.decisions[(sig_ts, sig.side)] = why[0] if why else "executed"


def open_limits() -> RiskLimits:
    """The same bet size, none of the filters: for hypothetical outcomes only."""
    return RiskLimits(max_daily_loss_frac=1.0, max_drawdown_frac=1.0, max_trades_per_day=10 ** 6, allow_short=True,
                      entry_start=time(0), entry_end=time(23, 59), max_signal_age=timedelta(minutes=5), min_stop_bps=0.0)


def _outcome(t) -> dict:
    return {"entry": t.entry_ts.isoformat(), "exit": t.exit_ts.isoformat(), "qty": t.qty, "entry_price": round(t.entry_price, 4),
            "exit_price": round(t.exit_price, 4), "exit_reason": t.exit_reason, "net_usd": round(t.net_pnl, 2),
            "net_bps": round(t.net_pnl / (t.qty * t.entry_price) * 1e4, 2), "r": round(t.r_multiple, 3)}


def replay(book: dict, bars: list[Bar], start: date, equity: float, sessions: list[date], costs=COSTS, limits=None) -> dict:
    make = MAKERS[book["strategy"]]
    rec = Recorder(make(book["allow_short"]), start)
    bt = LedgerBacktester(rec, limits or RiskLimits(allow_short=book["allow_short"]), costs, equity, **AS_LIVE)
    res = bt.run(bars)
    done = {(t.entry_ts, t.side): t for t in res.trades}
    rows = []
    for bar, s in rec.entries:
        why = bt.decisions.get((bar.ts, s.side), "after_flatten_or_halt")
        row = {"book": book["id"], "signal": bar.ts.isoformat(), "side": s.side, "close": bar.close, "stop": round(s.stop, 4),
               "why": s.reason, "decision": "executed" if why == "executed" else "refused",
               "refused_by": None if why == "executed" else why}
        if why == "executed":
            t = next(t for (ts, side), t in done.items() if side == s.side and timedelta(0) < ts - bar.ts <= timedelta(minutes=5))
            row["outcome"] = _outcome(t)
        else:
            one = Recorder(make(book["allow_short"]), start, only=(bar.ts, s.side))
            alt = Backtester(one, open_limits(), costs, equity, **AS_LIVE).run([b for b in bars if b.ts.date() <= bar.ts.date()])
            row["hypothetical"] = _outcome(alt.trades[0]) if alt.trades else {"not_executable": dict(alt.rejections)}
        rows.append(row)
    closes = {ts.date(): eq for ts, eq in res.equity_curve}
    rets, prev = {}, equity
    for d in sessions:                                   # None = no data that day; 0.0 = no trade
        rets[d.isoformat()] = round(closes[d] / prev - 1, 9) if d in closes else None
        prev = closes.get(d, prev)
    return {"id": book["id"], "baseline": bool(book.get("baseline")), "trades": len(res.trades),
            "net_usd": round(sum(t.net_pnl for t in res.trades), 2), "signals": len(rows), "halted": res.halted,
            "borrow_not_charged_usd": round(sum(borrow_fee(t.qty * t.entry_price) for t in res.trades if t.side < 0), 2),
            "daily_returns": rets, "ledger": rows}


def filters(ledger: list[dict]) -> dict:
    """Per refusal reason: what the refused signals would have made (hypothetical), one position at a time."""
    out = defaultdict(lambda: {"refused": 0, "missed_profit_usd": 0.0, "avoided_loss_usd": 0.0, "not_executable": 0, "overlapping": 0})
    taken = defaultdict(list)                            # (book, filter or None for its own trades) -> [(entry, exit)]
    for r in ledger:
        if r["decision"] == "executed":
            taken[r.get("book"), None].append((r["outcome"]["entry"], r["outcome"]["exit"]))
    for r in sorted(ledger, key=lambda r: r["signal"]):
        if r["decision"] == "refused":
            f, h = out[r["refused_by"]], r["hypothetical"]
            f["refused"] += 1
            if "net_usd" not in h:
                f["not_executable"] += 1
                continue
            mine = taken[r.get("book"), r["refused_by"]]
            if any(h["entry"] < b and a < h["exit"] for a, b in [*taken[r.get("book"), None], *mine]):
                f["overlapping"] += 1
                continue
            mine.append((h["entry"], h["exit"]))
            if h["net_usd"] > 0:
                f["missed_profit_usd"] = round(f["missed_profit_usd"] + h["net_usd"], 2)
            else:
                f["avoided_loss_usd"] = round(f["avoided_loss_usd"] - h["net_usd"], 2)
    return {k: {**v, "net_effect_of_filter_usd": round(v["avoided_loss_usd"] - v["missed_profit_usd"], 2)} for k, v in sorted(out.items())}


PRICE_BPS, EXIT_MIN = 10.0, 2.0       # further apart than this is a difference


def paper_trades(orders: list[dict], prefix: str) -> tuple[dict, set, int]:
    """({(signal, side): trade}, entries that filled nothing, orders of an unreadable name) from the broker's
    records. An exit is a leg of the entry, or an order that carries the entry's key."""
    mine = [o for o in orders if str(o.get("client_order_id", "")).startswith(prefix + "-")]
    out, empty, bad = {}, set(), 0
    for o in mine:
        key = o["client_order_id"][len(prefix) + 3:]
        if not o["client_order_id"].startswith(prefix + "-e-"):
            continue
        try:
            k = (datetime.strptime(key[:12], "%Y%m%d%H%M").isoformat(), {"L": 1, "S": -1}[key[12:]])
        except (ValueError, KeyError):
            bad += 1
            continue
        qty = _num(o.get("filled_qty") or 0, "filled qty")
        if qty <= EPS:
            empty.add(k)
            continue
        if o.get("side") != ("buy" if k[1] > 0 else "sell"):
            bad += 1
            continue
        away = {x.get("id"): x for x in [*(o.get("legs") or []), *(y for x in mine if x["client_order_id"].startswith((f"{prefix}-x-{key}-", f"{prefix}-s-{key}-")) for y in (x, *(x.get("legs") or [])))]}
        gone = [x for x in away.values() if _num(x.get("filled_qty") or 0, "filled qty") > EPS]
        if any(x.get("side") != ("sell" if k[1] > 0 else "buy") for x in gone):          # a fill the same way closes nothing
            bad += 1
            continue
        parts = [(_num(x["filled_qty"], "filled qty"), _num(x.get("filled_avg_price"), "fill price"), to_local(x.get("filled_at") or x["updated_at"])) for x in gone]
        n = sum(q for q, _, _ in parts)
        out[k] = {"qty": qty, "entry_price": _num(o.get("filled_avg_price"), "fill price"), "exit_qty": n,
                  "exit_price": sum(q * p for q, p, _ in parts) / n if n else None, "exit": max((t for _, _, t in parts), default=None)}
    return out, empty, bad


def compare_paper(rows: list[dict], orders: list[dict], prefix: str) -> dict:
    """The replay's executed trades against what the broker filled for the paper runner. ``both`` entered in
    both; ``differences`` says in what such a trade is not the same trade."""
    live, empty, bad = paper_trades(orders, prefix)
    mine = {(r["signal"], r["side"]): r["outcome"] for r in rows if r["decision"] == "executed"}
    fmt = lambda s: sorted(f"{t} {'long' if d > 0 else 'short'}" for t, d in s)  # noqa: E731
    diff = []
    for k in sorted(mine.keys() & live.keys()):
        a, b, d = mine[k], live[k], {}
        if abs(a["qty"] - b["qty"]) > EPS:
            d["qty"] = [a["qty"], b["qty"]]
        if abs(b["entry_price"] / a["entry_price"] - 1) * 1e4 > PRICE_BPS:
            d["entry_price"] = [a["entry_price"], round(b["entry_price"], 4)]
        if abs(b["exit_qty"] - b["qty"]) > EPS:
            d["exit_qty"] = [a["qty"], b["exit_qty"]]          # still open, or closed by somebody else
        else:
            if abs(b["exit_price"] / a["exit_price"] - 1) * 1e4 > PRICE_BPS:
                d["exit_price"] = [a["exit_price"], round(b["exit_price"], 4)]
            if abs((b["exit"] - datetime.fromisoformat(a["exit"])).total_seconds()) > EXIT_MIN * 60:
                d["exit_time"] = [a["exit"], b["exit"].isoformat()]
        if d:
            diff.append({"trade": fmt([k])[0], **d})
    return {"both": fmt(mine.keys() & live.keys()), "replay_only": fmt(mine.keys() - live.keys()), "paper_only": fmt(live.keys() - mine.keys()),
            "not_filled": fmt(empty), "unreadable": bad, "differences": diff}


def in_session(bars: list[Bar], calendar: dict[date, time]) -> list[Bar]:
    """Trading days only, without the prints after an early close."""
    return [b for b in bars if b.ts.date() in calendar and b.ts.time() < calendar[b.ts.date()]]


def build(cfg: dict, bars: dict[str, list[Bar]], calendar: dict[date, time], orders: list[dict] | None = None) -> dict:
    start = date.fromisoformat(cfg["start_date"])
    sessions = sorted(d for d in calendar if d >= start)
    books = [replay(b, in_session(bars.get(b["symbol"], []), calendar), start, cfg["equity"], sessions) for b in cfg["books"]]
    out = {"note": NOTE, "from": str(start), "to": str(sessions[-1]) if sessions else None, "sessions": len(sessions),
           "books": books, "filters": filters([r for b in books for r in b["ledger"]])}
    if orders is not None:
        for b, res in zip(cfg["books"], books):
            if b.get("paper_prefix"):
                out["paper_comparison"] = {"book": b["id"], **compare_paper(res["ledger"], orders, b["paper_prefix"])}
    return out


def report(r: dict) -> str:
    L = [r["note"], f"{r['from']}..{r['to']}: {r['sessions']} sessions", "",
         f"{'book':<12} {'signals':>7} {'trades':>6} {'net $':>9} {'last day':>9}"]
    for b in r["books"]:
        last = list(b["daily_returns"].values())[-1] if b["daily_returns"] else None
        L.append(f"{b['id']:<12} {b['signals']:>7} {b['trades']:>6} {b['net_usd']:>9.2f} "
                 f"{'no data' if last is None else f'{last * 1e4:.2f} bp':>9}")
    L += ["", f"decisions on {r['to']}:"]
    for b in r["books"]:
        for x in b["ledger"]:
            if x["signal"].startswith(r["to"] or "-"):
                h = x.get("outcome") or x["hypothetical"]
                tag = "executed" if x["decision"] == "executed" else f"refused ({x['refused_by']}), hypothetical"
                L.append(f"  {b['id']:<12} {x['signal'][11:16]} {'long ' if x['side'] > 0 else 'short'} {tag}: "
                         + (f"{h['net_usd']:+.2f} $ ({h['net_bps']:+.1f} bp, {h['r']:+.2f} R)" if "net_usd" in h else str(h)))
    L += ["", f"filters since start (hypothetical): {json.dumps(r['filters'])}"]
    if "paper_comparison" in r:
        L.append(f"replay vs the paper runner's orders: {json.dumps(r['paper_comparison'])}")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=CONFIG)
    ap.add_argument("--out", default="shadow.json")
    a = ap.parse_args(argv)
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret, http=read_only(_http))      # anything but GET is refused
    clock = broker.clock()
    if clock["is_open"]:
        print("market open: the shadow replay runs after the close", file=sys.stderr)
        return 0
    today = datetime.fromisoformat(clock["timestamp"]).date()
    first = date.fromisoformat(cfg["start_date"]) - timedelta(days=cfg["warmup_days"])
    cal = broker._call("GET", f"/v2/calendar?start={first}&end={today}")
    now = datetime.fromisoformat(clock["timestamp"]).replace(tzinfo=None)
    calendar = {date.fromisoformat(c["date"]): time.fromisoformat(c["close"]) for c in cal}
    calendar = {d: t for d, t in calendar.items() if datetime.combine(d, t) < now}      # finished sessions
    if not any(d >= date.fromisoformat(cfg["start_date"]) for d in calendar):
        print("no finished session since start_date yet")
        return 0
    syms = sorted({b["symbol"] for b in cfg["books"]})
    raw = fetch_bars(syms, f"{first}T00:00:00Z", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), key, secret, feed="iex")
    bars = {s: [Bar(s, datetime.fromisoformat(r["timestamp"]), float(r["open"]), float(r["high"]), float(r["low"]),
                    float(r["close"]), float(r["volume"])) for r in to_session_rows(raw.get(s, []))] for s in syms}
    paper = next((b for b in cfg["books"] if b.get("paper_prefix")), None)
    orders = broker.orders(paper["symbol"], f"{cfg['start_date']}T00:00:00Z") if paper else None
    res = build(cfg, bars, calendar, orders)
    if public.on_github():                      # public: beside the replay's rows even a count says which entries the bot made
        res.pop("paper_comparison", None)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    print(report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
