import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from trading.models import Bar, Signal  # noqa: E402
from trading.strategy import Strategy  # noqa: E402


def bars(rows, symbol="T", start=datetime(2026, 1, 5, 9, 40)):
    """rows of (open, high, low, close), one minute apart."""
    out = []
    for i, (o, h, l, c) in enumerate(rows):
        out.append(Bar(symbol, start + timedelta(minutes=i), o, h, l, c, 10_000))        # a tenth of it fills every order of these tests
    return out


class Script(Strategy):
    """Emits the given Signal after the bar with the given index (per symbol)."""

    def __init__(self, plan):
        self.plan = plan
        self.seen = {}
        self.calls = []

    def on_bar(self, bar, position):
        i = self.seen.get(bar.symbol, 0)
        self.seen[bar.symbol] = i + 1
        self.calls.append((bar.ts, position is not None))
        sig = self.plan.get(i)
        return [sig] if sig else []
