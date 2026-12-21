"""Deterministic risk layer.

Every entry passes through ``RiskManager.size``. The risk layer, not the
strategy, decides the quantity, and it can always say no. Limits are checked in
code, never by a language model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .models import Position, Signal


@dataclass(frozen=True)
class RiskLimits:
    risk_per_trade: float = 0.0025          # fraction of equity lost if the stop is hit
    max_position_frac: float = 0.25         # notional of one position / equity
    max_gross_frac: float = 1.0             # total notional / equity (no leverage)
    max_open_positions: int = 4
    max_daily_loss_frac: float = 0.01       # stop for the day, flatten everything
    max_drawdown_frac: float = 0.05         # stop until a human resets it
    max_trades_per_day: int = 20
    allow_short: bool = False
    entry_start: time = time(9, 35)
    entry_end: time = time(15, 45)
    flatten_at: time = time(15, 55)
    max_signal_age: timedelta = timedelta(minutes=2)
    min_stop_bps: float = 5.0               # stops tighter than this are mostly cost


class RiskManager:
    def __init__(self, limits: RiskLimits, initial_equity: float):
        self.limits = limits
        self.peak = initial_equity
        self.day: date | None = None
        self.day_start = initial_equity
        self.trades_today = 0
        self.halted = False       # drawdown breach: persists across days
        self.day_halted = False   # daily loss breach: resets next session

    def on_new_day(self, day: date, equity: float) -> None:
        self.day = day
        self.day_start = equity
        self.trades_today = 0
        self.day_halted = False

    def update(self, equity: float) -> bool:
        """Record equity. Returns True when trading must stop and positions be flattened."""
        self.peak = max(self.peak, equity)
        if equity <= self.peak * (1 - self.limits.max_drawdown_frac):
            self.halted = True
        if equity <= self.day_start * (1 - self.limits.max_daily_loss_frac):
            self.day_halted = True
        return self.halted or self.day_halted

    def size(
        self,
        signal: Signal,
        price: float,
        equity: float,
        positions: dict[str, Position],
        marks: dict[str, float],
        ts: datetime,
        signal_ts: datetime,
        max_age: timedelta | None = None,
    ) -> tuple[int, str]:
        """Quantity (unsigned) for an entry at ``price``, or 0 and the reason it was refused.
        ``max_age`` lets a strategy demand a fresher fill than the global limit, never a staler one."""
        lim = self.limits
        age_limit = min(lim.max_signal_age, max_age) if max_age else lim.max_signal_age
        if self.halted:
            return 0, "halted_drawdown"
        if self.day_halted:
            return 0, "halted_daily_loss"
        if signal.side not in (1, -1):
            return 0, "bad_side"
        if not (lim.entry_start <= ts.time() < lim.entry_end):
            return 0, "outside_window"
        if ts - signal_ts > age_limit:
            return 0, "stale_signal"
        if signal.side < 0 and not lim.allow_short:
            return 0, "short_disabled"
        if self.trades_today >= lim.max_trades_per_day:
            return 0, "max_trades"
        if signal.symbol in positions:
            return 0, "already_open"
        if len(positions) >= lim.max_open_positions:
            return 0, "max_positions"
        if signal.stop is None or not math.isfinite(signal.stop) or price <= 0 or equity <= 0:
            return 0, "no_stop"
        dist = (price - signal.stop) * signal.side
        if dist <= 0:
            return 0, "stop_wrong_side"
        if dist / price * 1e4 < lim.min_stop_bps:
            return 0, "stop_too_tight"
        if signal.target is not None and (signal.target - price) * signal.side <= 0:
            # the fill (after costs) already reached the target: the trade's premise is gone
            return 0, "target_passed"
        qty = math.floor(equity * lim.risk_per_trade / dist)
        qty = min(qty, math.floor(equity * lim.max_position_frac / price))
        gross = sum(abs(p.qty) * marks.get(s, p.entry_price) for s, p in positions.items())
        qty = min(qty, math.floor(max(0.0, equity * lim.max_gross_frac - gross) / price))
        if qty <= 0:
            return 0, "size_zero"
        self.trades_today += 1
        return qty, "ok"
