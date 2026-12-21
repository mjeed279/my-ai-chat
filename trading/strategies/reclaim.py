"""Fixed research hypothesis. Session VWAP is approximated from minute HLC3.
One attempt after a dip and recovery on above-average volume before noon.
Use exchange-local validated bars and a one-minute signal age for replay.
"""
from dataclasses import dataclass
from datetime import time, timedelta
from math import isfinite

from ..models import Bar, Position, Signal
from ..strategy import Strategy


@dataclass
class _Session:
    count: int = 0
    volume: float = 0
    value: float = 0
    dip_low: float | None = None
    finished: bool = False


class VWAPReclaim(Strategy):
    name = "vwap_reclaim"

    def __init__(self):
        self.on_day(None)

    def on_day(self, day):
        self.sessions: dict[str, _Session] = {}

    def on_bar(self, bar: Bar, position: Position | None) -> list[Signal]:
        if not time(9, 30) <= bar.ts.time() < time(12):
            return []
        s = self.sessions.setdefault(bar.symbol, _Session())
        if s.finished:
            return []
        start = bar.ts.replace(hour=9, minute=30, second=0, microsecond=0)
        if (bar.ts != start + timedelta(minutes=s.count)
                or not isfinite(bar.volume) or bar.volume <= 0):
            # An incomplete session cannot support a session VWAP.
            s.finished = True
            return []
        previous_volume = s.volume
        s.value += (bar.high + bar.low + bar.close) / 3 * bar.volume
        s.volume += bar.volume
        if not isfinite(s.value) or not isfinite(s.volume):
            s.finished = True
            return []
        vwap = s.value / s.volume
        low = s.dip_low
        s.dip_low = bar.low if bar.close <= vwap else None
        s.count += 1
        if (s.count <= 15 or position is not None or low is None or bar.close <= vwap
                or bar.volume <= previous_volume / (s.count - 1)):
            return []
        stop = min(low, bar.low)
        target = bar.close + 2 * (bar.close - stop)
        if stop >= bar.close or not isfinite(target):
            return []
        s.finished = True
        return [Signal(bar.symbol, 1, stop=stop, target=target, reason=self.name)]
