import unittest
from datetime import datetime, timedelta

from tests.trading.helpers import bars  # noqa: F401  (sets sys.path)
from trading.models import Position, Signal
from trading.risk import RiskLimits, RiskManager

T = datetime(2026, 1, 5, 10, 0)


def size(sig, price=100.0, equity=100_000.0, positions=None, limits=None, ts=T, sig_ts=None, rm=None):
    rm = rm or RiskManager(limits or RiskLimits(), equity)
    return rm.size(sig, price, equity, positions or {}, {}, ts, sig_ts or ts - timedelta(minutes=1))


class Sizing(unittest.TestCase):
    def test_risk_based_quantity(self):
        # 0.25% of 100k = 250 at risk, 1.0 per share to stop -> 250 shares
        self.assertEqual(size(Signal("A", 1, stop=99)), (250, "ok"))

    def test_capped_by_position_notional(self):
        # wide-open risk would allow 2500 shares, 25% notional cap allows 250
        self.assertEqual(size(Signal("A", 1, stop=99.9), limits=RiskLimits(min_stop_bps=0))[0], 250)

    def test_capped_by_gross_exposure(self):
        pos = {f"S{i}": Position(f"S{i}", 300, 100, 90, None, T, 0, "") for i in range(3)}
        self.assertEqual(size(Signal("A", 1, stop=99), positions=pos)[0], 100)

    def test_rejections(self):
        cases = {
            "no_stop": dict(sig=Signal("A", 1)),
            "stop_wrong_side": dict(sig=Signal("A", 1, stop=101)),
            "stop_too_tight": dict(sig=Signal("A", 1, stop=99.99)),
            "short_disabled": dict(sig=Signal("A", -1, stop=101)),
            "outside_window": dict(sig=Signal("A", 1, stop=99), ts=T.replace(hour=9, minute=31)),
            "stale_signal": dict(sig=Signal("A", 1, stop=99), sig_ts=T - timedelta(minutes=10)),
            "bad_side": dict(sig=Signal("A", 2, stop=99)),
            "already_open": dict(sig=Signal("A", 1, stop=99),
                                 positions={"A": Position("A", 1, 100, 90, None, T, 0, "")}),
        }
        for why, kw in cases.items():
            with self.subTest(why):
                self.assertEqual(size(**kw), (0, why))

    def test_max_positions_and_trades(self):
        pos = {f"S{i}": Position(f"S{i}", 1, 100, 90, None, T, 0, "") for i in range(4)}
        self.assertEqual(size(Signal("A", 1, stop=99), positions=pos), (0, "max_positions"))
        rm = RiskManager(RiskLimits(max_trades_per_day=2), 100_000)
        for _ in range(2):
            self.assertEqual(size(Signal("A", 1, stop=99), rm=rm)[1], "ok")
        self.assertEqual(size(Signal("A", 1, stop=99), rm=rm), (0, "max_trades"))


class Halts(unittest.TestCase):
    def test_daily_loss_halts_for_the_day_only(self):
        rm = RiskManager(RiskLimits(), 100_000)
        rm.on_new_day(T.date(), 100_000)
        self.assertFalse(rm.update(99_500))
        self.assertTrue(rm.update(99_000))
        self.assertEqual(size(Signal("A", 1, stop=99), rm=rm), (0, "halted_daily_loss"))
        rm.on_new_day(T.date() + timedelta(days=1), 99_000)
        self.assertEqual(size(Signal("A", 1, stop=99), rm=rm)[1], "ok")

    def test_drawdown_halt_persists(self):
        rm = RiskManager(RiskLimits(max_daily_loss_frac=1), 100_000)
        rm.update(110_000)
        self.assertTrue(rm.update(104_500))   # 5% off the 110k peak
        rm.on_new_day(T.date() + timedelta(days=1), 104_500)
        self.assertEqual(size(Signal("A", 1, stop=99), rm=rm), (0, "halted_drawdown"))


if __name__ == "__main__":
    unittest.main()
