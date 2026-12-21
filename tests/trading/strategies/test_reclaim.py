import unittest
from datetime import datetime, timedelta

from trading.backtest import Backtester
from trading.models import Bar
from trading.risk import RiskLimits
from trading.strategies.reclaim import VWAPReclaim


def bar(i, close=100, volume=100, symbol="A"):
    ts = datetime(2026, 1, 5, 9, 30) + timedelta(minutes=i)
    return Bar(symbol, ts, close, close + .1, close - .1, close, volume)


def setup(symbol="A"):
    return [bar(i, symbol=symbol) for i in range(14)] + [bar(14, 99, symbol=symbol)]


def feed(strategy, bars):
    return [signal for b in bars for signal in strategy.on_bar(b, None)]


class ReclaimTests(unittest.TestCase):
    def test_one_attempt_and_reset(self):
        s = VWAPReclaim()
        bars = setup() + [bar(15, 101, 200)]
        signal, = feed(s, bars)
        self.assertEqual(signal.side, 1)
        self.assertAlmostEqual(signal.stop, 98.9)
        self.assertAlmostEqual(signal.target, 105.2)
        self.assertFalse(feed(s, [bar(16, 99), bar(17, 101, 300)]))
        s.on_day(None)
        self.assertEqual(feed(s, bars), [signal])

    def test_volume_weighting_changes_cross(self):
        bars = setup()
        bars[0] = bar(0, 105, 10000)
        self.assertFalse(feed(VWAPReclaim(), bars + [bar(15, 101, 1100)]))

    def test_warmup_and_filter(self):
        self.assertFalse(feed(VWAPReclaim(), setup()[:13] + [bar(13, 99), bar(14, 101, 200)]))
        for b in [bar(15, 101), bar(15, 98, 200), bar(16, 101, 200)]:
            self.assertFalse(feed(VWAPReclaim(), setup() + [b]))
        s = VWAPReclaim()
        feed(s, setup())
        self.assertFalse(s.on_bar(bar(15, 101, 200), object()))

    def test_invalid_volume_and_missing_open(self):
        for v in [0, -1, float('nan'), float('inf')]:
            self.assertFalse(feed(VWAPReclaim(), [bar(0, volume=v)] + setup()[1:] + [bar(15, 101, 200)]))
        self.assertFalse(feed(VWAPReclaim(), setup()[1:] + [bar(15, 101, 200)]))

    def test_independent_symbols(self):
        s = VWAPReclaim()
        feed(s, setup() + setup("B"))
        self.assertEqual([x.symbol for x in feed(s, [bar(15, 101, 200, "B"), bar(15, 101, 200)])],
                         ["B", "A"])

    def test_next_open_and_stale_rejection(self):
        bars = setup() + [bar(15, 101, 200)]
        limits = RiskLimits(max_signal_age=timedelta(minutes=1))
        trade, = Backtester(VWAPReclaim(), limits).run(bars + [bar(16, 102), bar(17, 103)]).trades
        self.assertEqual(trade.entry_ts, bar(16).ts)
        self.assertGreater(trade.entry_price, 102)
        late = Backtester(VWAPReclaim(), limits).run(bars + [bar(17, 102)])
        self.assertFalse(late.trades)
        self.assertEqual(late.rejections["stale_signal"], 1)

    def test_noon_cutoff(self):
        bars = [bar(i) for i in range(149)] + [bar(149, 99), bar(150, 101, 200)]
        self.assertFalse(feed(VWAPReclaim(), bars))

    def test_fixed_noise_control(self):
        from trading.data import synthetic
        from trading.metrics import summarize
        from trading.research import trials_total, verdict
        bars = synthetic(days=200, seed=0)
        limits = RiskLimits(max_signal_age=timedelta(minutes=1))
        result = Backtester(VWAPReclaim(), limits).run(bars)
        self.assertGreaterEqual(len(result.trades), 100)
        self.assertEqual(verdict(summarize(result, trials_total())), "no_edge_after_costs")
