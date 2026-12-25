"""Event-driven intraday backtester.

Rules that keep results honest:
- A signal made at a bar's close is filled at the next bar's open, never the same bar.
- Pending signals never carry across sessions; every position is flat by ``flatten_at``.
- When a bar touches both the stop and the target, the stop is assumed to fill first.
- A bar that opens beyond the stop fills at the open (gap), with slippage.
- Targets fill only when the price trades through them, at the target price.
- The risk layer sizes every entry and flattens everything when a loss limit is hit.
- One minute, several symbols: every fill at the open comes first (exits, then entries), decided on
  the previous closes; the stops and targets inside the minute follow, then the closes. No symbol's
  close, high or low of a minute reaches another symbol's order of that minute.
- An entry is sized at its full price, the impact of its own size included, so the notional and
  risk caps hold after costs.
- One symbol fills at most ``max_participation`` of a bar's volume (default ``PARTICIPATION``, a tenth;
  ``None`` = no limit). What an entry does not get is cancelled; what an exit does not get is sent again
  at the next bar's open. The last bar of the day closes the rest anyway and counts it in
  ``forced_exits``, as it does a position whose symbol stopped trading.
- Loss limits are judged inside the minute too, at the worst price of every open position at once (its
  stop, when that was in reach and could be filled). If a limit falls there, everything is sold at those
  worst prices, whatever the close or a target says. The lows of two symbols need not coincide: this
  errs on the dear side. ``intrabar_limits=False`` judges closes only, as the live paper runner does.
- A position without a bar for more than ``max_mark_age`` (one missing bar) has no known value: no entry is
  sized while there is one, the limits count it at its stop if that is worse than its last price, and if
  it never trades again it is closed there.
- Orders of several symbols in one minute in the same direction meet books that thin out together:
  each pays the impact of its own share of the volume plus ``joint`` times the shares of the others.
  1 (default) treats them as one book, the dearest case; 0 as strangers.
- A short sale pays ``borrow_rate`` a year for one day (``costs.borrow_fee``), reported in ``borrow``.
- Impossible, doubled or disordered bars are refused, not repaired.

What minute bars cannot show stays out: the place in the queue and the depth of the book. Neither can
be computed from any free source, so their effect is bounded. A target fills when the price trades
*through* it, by then every order resting there has been filled (last in the queue);
``touch_targets`` fills it at the first touch (first in the queue). The truth lies between the two
runs, and the default is the worse end. ``LIQUIDITY`` lists the harsher runs that a result has to survive
before anybody may call it positive (``bounds``).
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import groupby

from .costs import BORROW_ANNUAL, CostModel, borrow_fee
from .data import validate
from .models import Bar, Position, Signal, Trade, bad_signal
from .risk import RiskLimits, RiskManager

PARTICIPATION = 0.1       # of a minute's volume. An assumption: above a tenth an order is said to move the price by itself
LIQUIDITY = {"a_fifth_of_the_volume": {"share": 0.2}, "assumed_costs_x2": {"times": 2.0}}


@dataclass
class Result:
    initial_equity: float
    equity_curve: list[tuple[datetime, float]] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    rejections: Counter = field(default_factory=Counter)
    delayed_fills: int = 0   # entries filled more than one minute after the signal (data gaps)
    partial_fills: int = 0   # orders the bar's volume filled only in part
    forced_exits: int = 0    # closed at the end of the day beyond the volume or at an old price: not realistic fills
    unknown_volume_fills: int = 0    # filled in full because the bar's volume is unknown
    halted: bool = False
    intrabar_halts: int = 0  # a loss limit fell inside a minute
    borrow: float = 0.0      # dollars paid for borrowed shares
    assumed: dict = field(default_factory=dict)      # the assumptions this run rests on

    def unreal(self) -> float:
        """Share of the trades with a fill that minute data does not support."""
        return (self.forced_exits + self.unknown_volume_fills) / len(self.trades) if self.trades else 0.0


def bounds(run, costs, participation: float | None = PARTICIPATION) -> dict[str, dict]:
    """The same study under every case of ``LIQUIDITY``. ``run(costs, max_participation)`` returns its
    summary; kept is what the verdict asks: is there still money in it?"""
    out = {}
    for name, how in LIQUIDITY.items():
        s = run(costs.stressed(how["times"]) if "times" in how else costs, (participation or 1.0) * how.get("share", 1.0))
        out[name] = {k: s.get(k) for k in ("trades", "total_return", "avg_r", "profit_factor")}
    return out


def survives(b: dict | None) -> bool:
    """Was every harsher case run, and did each still earn something?"""
    good = lambda x: isinstance(x, (int, float)) and math.isfinite(x) and x > 0  # noqa: E731
    return bool(b) and set(b) >= set(LIQUIDITY) and all(good(v.get("total_return")) and good(v.get("avg_r")) for v in b.values())


class Backtester:
    def __init__(self, strategy, limits: RiskLimits | None = None,
                 costs: CostModel | None = None, initial_equity: float = 100_000.0,
                 max_participation: float | None = PARTICIPATION, touch_targets: bool = False,
                 max_mark_age: timedelta = timedelta(minutes=2), intrabar_limits: bool = True,
                 joint: float = 1.0, borrow_rate: float = BORROW_ANNUAL):
        if max_participation is not None and not 0 < max_participation <= 1:
            raise ValueError(f"max_participation {max_participation}")
        if not (0 <= joint <= 1 and 0 <= borrow_rate < 10):
            raise ValueError(f"joint {joint}, borrow_rate {borrow_rate}")
        self.intrabar_limits, self.joint, self.borrow_rate = intrabar_limits, joint, borrow_rate
        self.max_participation, self.touch_targets, self.max_mark_age = max_participation, touch_targets, max_mark_age
        self.strategy = strategy
        self.limits = limits or RiskLimits()
        self.costs = costs or CostModel()
        self.initial_equity = initial_equity

    def run(self, bars: list[Bar]) -> Result:
        bars = sorted(validate(bars), key=lambda b: (b.ts, b.symbol))     # merges symbols; each must come in order
        groups = [(ts, list(g)) for ts, g in groupby(bars, key=lambda b: b.ts)]
        res = Result(self.initial_equity, assumed={"max_participation": self.max_participation, "borrow_rate": self.borrow_rate, "joint_impact": self.joint,
                                                   "intrabar_limits": self.intrabar_limits, "queue": "first" if self.touch_targets else "last"})
        risk = RiskManager(self.limits, self.initial_equity)
        self._cash = self.initial_equity
        self._pos: dict[str, Position] = {}
        self._marks: dict[str, float] = {}
        self._marked: dict[str, datetime] = {}
        self._prev: dict = {}   # last completed bar per symbol: the cost model's reference
        self._due: dict[str, str] = {}       # exits still to be filled, at the symbol's next open -> reason
        self._parts: dict[str, list] = {}    # filled parts of an unfinished exit: [shares, value, fees]
        self._today = self.costs
        pending: dict[str, tuple[Signal, datetime]] = {}
        day = None

        for i, (ts, group) in enumerate(groups):
            if ts.date() != day:
                day = ts.date()
                pending.clear()
                if hasattr(self.costs, "on"):
                    self._today = self.costs.on(day)
                risk.on_new_day(day, self._equity())
                if hasattr(self.strategy, "on_day"):
                    self.strategy.on_day(day)
            last_of_day = i + 1 == len(groups) or groups[i + 1][0].date() != day
            self._bars = {b.symbol: b for b in group}
            self._room = {b.symbol: self._capacity(b) for b in group}
            self._crowd: dict[tuple[str, int], float] = {}      # (symbol, side) -> share of its book taken this minute

            leaving = {}
            for bar in group:                           # at the open: exits first, they free capital
                sym = bar.symbol
                why = self._due.pop(sym, None)
                if sym in pending and pending[sym][0].side == 0:
                    del pending[sym]
                    why = why or "signal_exit"
                if sym in self._pos:                # a gap over the stop or the target is a fill at the open too
                    hit = None if why else self._exit_hit(self._pos[sym], bar, self._prev.get(sym))
                    why = why or (hit[1] if hit and hit[1].endswith("_gap") else None)
                    if why:
                        leaving[sym] = (bar, why)
                        self._join(self._pos[sym])
            for sym, (bar, why) in leaving.items():     # everybody who leaves now is known: each pays for the crowd
                p = self._pos[sym]
                price = self._fill(-p.side, bar.open, sym, p.qty) if not why.endswith("_gap") else self._exit_hit(p, bar, self._prev.get(sym))[0]
                self._exit(sym, price, ts, why, res)
            if pending:
                risk.update(self._equity())             # a loss just taken counts before the next entry
            for bar in group:
                if bar.symbol in pending:
                    self._enter(*pending.pop(bar.symbol), bar, risk, res)
            inside = [b for b in group if b.symbol in self._pos and b.symbol not in self._due]
            hits = {b.symbol: self._exit_hit(self._pos[b.symbol], b, self._prev.get(b.symbol)) for b in inside}      # inside the minute
            worst = self._worst(ts, hits) if self.intrabar_limits and self._pos else {}
            if worst and not (risk.halted or risk.day_halted) and risk.dip(self._cash + sum(p.qty * worst[s] for s, p in self._pos.items())):
                res.intrabar_halts += 1
                pending.clear()
                for bar in inside:
                    self._join(self._pos[bar.symbol])
                for bar in inside:                      # out at the worst price: when the limit fell nobody knew the close
                    sym, hit = bar.symbol, hits[bar.symbol]
                    p = self._pos[sym]
                    if hit and hit[1] == "stop":
                        self._exit(sym, self._exit_hit(p, bar, self._prev.get(sym))[0], ts, "stop", res)
                    else:
                        self._exit(sym, self._fill(-p.side, worst[sym], sym, p.qty), ts, "risk_halt", res)
                for sym in set(self._pos) - set(self._bars):
                    self._due.setdefault(sym, "risk_halt")
            else:
                for bar in inside:
                    if hits[bar.symbol] and hits[bar.symbol][1] != "target":
                        self._join(self._pos[bar.symbol])
                for bar in inside:
                    if hits[bar.symbol]:
                        price, why = self._exit_hit(self._pos[bar.symbol], bar, self._prev.get(bar.symbol))
                        self._exit(bar.symbol, price, ts, why, res)
            for bar in group:                           # the close
                self._marks[bar.symbol], self._marked[bar.symbol], self._prev[bar.symbol] = bar.close, ts, bar

            stop_all = risk.update(self._equity())
            if stop_all and (self._pos or pending):
                pending.clear()
                self._flatten(ts, "risk_halt", res, last_of_day)
                stop_all = risk.update(self._equity())
            closing = ts.time() >= self.limits.flatten_at or last_of_day
            if closing:
                pending.clear()
                self._flatten(ts, "end_of_day", res, last_of_day)
            # Strategies see every bar so their indicators stay current; signals are
            # kept only while new orders are allowed.
            for bar in group:
                for sig in self.strategy.on_bar(bar, self._pos.get(bar.symbol)) or []:
                    if sig.symbol != bar.symbol:
                        continue
                    if closing or stop_all:
                        res.rejections["after_flatten" if closing else "blocked_halt"] += 1
                    else:
                        pending[sig.symbol] = (sig, ts)
            res.equity_curve.append((ts, self._equity()))

        res.halted = risk.halted
        return res

    # internals -----------------------------------------------------------
    def _equity(self) -> float:
        return self._cash + sum(p.qty * self._marks.get(s, p.entry_price) for s, p in self._pos.items())

    def _join(self, p: Position, side: int = 0, qty: float = 0) -> None:
        """This position leaves (or ``side``/``qty`` enters) with a market order now: the others feel it."""
        ref = self._prev.get(p.symbol)
        vol = ref.volume * getattr(self.costs, "volume_scale", 1.0) if ref else math.nan
        share = 1.0 if math.isnan(vol) else abs(qty or p.qty) / max(vol, 1.0)
        key = (p.symbol, side or -p.side)
        self._crowd[key] = max(self._crowd.get(key, 0.0), share)

    def _fill(self, side: int, price: float, sym: str, qty: float) -> float:
        """The price of a market order, the pressure of the other symbols' orders of this minute included."""
        ref, extra = self._prev.get(sym), 0.0
        if ref and self.joint and not math.isnan(ref.volume):
            others = sum(x for (s, d), x in self._crowd.items() if d == side and s != sym)
            extra = self.joint * others * max(ref.volume * getattr(self.costs, "volume_scale", 1.0), 1.0)
        return self._today.market_fill(side, price, ref, abs(qty) + extra)

    def _worst(self, ts: datetime, hits: dict) -> dict[str, float]:
        """For each open position the worst price it may have had in this minute."""
        out = {}
        for sym, p in self._pos.items():
            bar, hit = self._bars.get(sym), hits.get(sym)
            if bar is None:
                out[sym] = self._old_mark(sym, ts)
            elif hit and hit[1] == "stop" and self._room[sym] >= abs(p.qty):
                out[sym] = hit[0]                       # sold there: it did not fall further with us
            else:
                out[sym] = bar.low if p.side > 0 else bar.high
        return out

    def _old_mark(self, sym: str, ts: datetime) -> float:
        """The value of a symbol without a bar now: its last price, or its stop when that price is too old to be trusted."""
        p = self._pos[sym]
        mark = self._marks.get(sym, p.entry_price)
        if ts - self._marked.get(sym, ts) <= self.max_mark_age:
            return mark
        return min(mark, p.stop) if p.side > 0 else max(mark, p.stop)

    def _capacity(self, bar: Bar) -> float:
        """Shares this bar can fill for us. Unknown volume cannot limit anything: it is counted."""
        if self.max_participation is None or math.isnan(bar.volume):
            return math.inf
        return math.floor(self.max_participation * bar.volume * getattr(self.costs, "volume_scale", 1.0) + 1e-9)

    def _enter(self, sig: Signal, sig_ts: datetime, bar: Bar, risk: RiskManager, res: Result) -> None:
        if bad_signal(sig):
            res.rejections["bad_signal"] += 1
            return
        if any(bar.ts - self._marked[s] > self.max_mark_age for s in self._pos):
            res.rejections["stale_marks"] += 1          # the equity to size with is not known
            return

        def size(price):
            return risk.size(sig, price, self._equity(), self._pos, dict(self._marks), bar.ts, sig_ts,
                             getattr(self.strategy, "max_signal_age", None))
        price = self._fill(sig.side, bar.open, sig.symbol, 0)
        qty, why = size(price)
        full = self._fill(sig.side, bar.open, sig.symbol, qty) if qty else price
        if full != price:                               # size again at the price that size would pay:
            risk.trades_today -= 1                      # fewer shares have less impact, so the caps hold
            again, why = size(full)
            qty = min(qty, again)
        if not qty:
            res.rejections[why] += 1
            return
        price = self._fill(sig.side, bar.open, sig.symbol, qty)
        got = int(min(qty, self._room[sig.symbol]))
        if not got:
            risk.trades_today -= 1   # sized but not taken
            res.rejections["no_volume"] += 1
            return
        res.partial_fills += got < qty
        res.unknown_volume_fills += math.isnan(bar.volume)
        self._room[sig.symbol] -= got
        if bar.ts - sig_ts > timedelta(minutes=1):
            res.delayed_fills += 1
        signed = got * sig.side
        fees = self._today.fees(sig.side, got, price)
        if sig.side < 0:
            rent = borrow_fee(got * price, self.borrow_rate)
            fees, res.borrow = fees + rent, res.borrow + rent
        self._cash -= signed * price + fees
        self._pos[sig.symbol] = Position(sig.symbol, signed, price, sig.stop, sig.target,
                                         bar.ts, fees, sig.reason)
        self._marks[sig.symbol], self._marked[sig.symbol] = price, bar.ts
        self._join(self._pos[sig.symbol], sig.side, got)
        if hasattr(self.strategy, "on_fill"):
            self.strategy.on_fill(sig, got)

    def _exit_hit(self, p: Position, bar: Bar, ref=None) -> tuple[float, str] | None:
        s = p.side
        exit_side = -s
        if (bar.open - p.stop) * s <= 0:
            return self._fill(exit_side, bar.open, p.symbol, p.qty), "stop_gap"
        if ((bar.low if s > 0 else bar.high) - p.stop) * s <= 0:
            return self._fill(exit_side, p.stop, p.symbol, p.qty), "stop"
        if p.target is not None:
            if (bar.open - p.target) * s > 0:
                return self._fill(exit_side, bar.open, p.symbol, p.qty), "target_gap"
            past = ((bar.high if s > 0 else bar.low) - p.target) * s
            if past > 0 or (past == 0 and self.touch_targets):
                return p.target, "target"
        return None

    def _exit(self, sym: str, price: float, ts: datetime, why: str, res: Result, force: bool = False) -> None:
        """Fill what the bar's volume allows. The rest of a target goes on resting; the rest of
        anything else is a market order for the next open."""
        p = self._pos[sym]
        side, want = p.side, abs(p.qty)
        q = int(min(want, self._room.get(sym, 0)))
        if q < want and force:
            q = want
            res.forced_exits += 1
        if sym in self._bars and q:
            self._room[sym] -= q
            res.unknown_volume_fills += math.isnan(self._bars[sym].volume)
        fees = self._today.fees(-side, q, price) if q else 0.0
        self._cash += side * q * price - fees
        done, value, paid = self._parts.pop(sym, (0, 0.0, 0.0))
        if q < want:
            res.partial_fills += q > 0
            p.qty -= side * q
            if done + q:
                self._parts[sym] = [done + q, value + q * price, paid + fees]
            if not why.startswith("target"):
                self._due[sym] = why
            return
        del self._pos[sym]
        self._due.pop(sym, None)
        qty = done + q
        avg = (value + q * price) / qty if done else price
        self._marks[sym] = price
        total_fees = p.entry_fees + paid + fees
        pnl = side * qty * (avg - p.entry_price) - total_fees
        res.trades.append(Trade(sym, side, qty, p.entry_ts, ts, p.entry_price, avg,
                                total_fees, pnl, qty * abs(p.entry_price - p.stop), why, p.reason))

    def _flatten(self, ts: datetime, why: str, res: Result, last: bool) -> None:
        """Close everything at this minute's close. A symbol without a bar now has no price now: it
        leaves at its next open, or on the day's last bar at its old price or its stop, the worse one (a forced exit)."""
        leaving = [s for s in self._pos if s in self._bars or last]
        for sym in leaving:
            self._join(self._pos[sym])
        for sym in list(self._pos):
            p = self._pos[sym]
            if sym in leaving:
                mark = self._marks.get(sym, p.entry_price) if sym in self._bars else self._old_mark(sym, ts)
                self._exit(sym, self._fill(-p.side, mark, sym, p.qty), ts, self._due.get(sym, why), res, force=last)
            else:
                self._due.setdefault(sym, why)
