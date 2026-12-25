"""The audit of 2026-12-24: half days, a blocked account, splits, partial fills in the fill audit,
the fixed-cost verdict, drawdown from the first day, folds without a training trade."""
import json
import os
import unittest
from datetime import date, datetime, time, timedelta
from unittest import mock

from tests.trading.test_paper import TODAY, calls, first, history, kinds, make, preload, quiet, utc
from trading import fills, paper
from trading.costs import DYNAMIC, NBBO, CostModel
from trading.data import synthetic
from trading.hours import close_time, regular
from trading.models import Bar
from trading.research import walk_forward
from trading.strategies import evaluate as ev
from trading.strategies.noise import NoiseBoundaryMomentum
from trading.strategy import Strategy

try:
    import numpy as np
except ImportError:
    np = None

PREREG = os.path.join(os.path.dirname(paper.__file__), "prereg")


def wire(day, minutes, price=lambda m: 100.0, factor=1.0):
    """The feed's rows for minutes after 09:30 New York (winter)."""
    t0 = utc(9, 30, d=day)
    return [{"t": (t0 + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ"), **{k: price(m) * factor for k in "ohlc"}, "v": 100} for m in minutes]


class HalfDays(unittest.TestCase):
    def test_the_rule_is_the_exchange_calendar(self):
        with open(os.path.join(PREREG, "nyse-2016-2026.json"), encoding="utf-8") as f:
            cal = json.load(f)
        early, d = set(cal["early_close_13_00"]), date(2016, 1, 1)
        while d <= date(2026, 12, 31):
            if d.weekday() < 5 and d.isoformat() not in cal["holidays"]:
                self.assertEqual(close_time(d), time(13) if d.isoformat() in early else time(16), d)
            d += timedelta(days=1)

    def test_live_bars_stop_at_the_early_close(self):
        half, full = date(2026, 12, 24), date(2026, 12, 23)
        rows = wire(full, (0, 389)) + wire(half, (0, 209, 210, 267))
        got = paper.live_bars("QQQ", utc(9, 30), utc(16, 0), "PK", "s", getter=lambda u, h: {"bars": {"QQQ": rows}})
        self.assertEqual([(b.ts.date(), b.ts.time()) for b in got],
                         [(full, time(9, 30)), (full, time(15, 59)), (half, time(9, 30)), (half, time(12, 59))])

    def test_a_late_print_no_longer_becomes_the_previous_close(self):
        half, nxt = date(2026, 12, 24), date(2026, 12, 28)
        at = lambda d, h, m, p: Bar("QQQ", datetime(d.year, d.month, d.day, h, m), p, p, p, p, 100)  # noqa: E731
        bars = [at(half, 9, 30, 100.0), at(half, 12, 59, 101.0), at(half, 13, 57, 99.0), at(nxt, 9, 30, 100.0)]
        seen = []
        for rows in (bars, regular(bars)):
            s = NoiseBoundaryMomentum()
            for b in rows:
                s.on_bar(b, None)
            seen.append(s.today["QQQ"].prev_close)
        self.assertEqual(seen, [99.0, 101.0])


class BlockedAccount(unittest.TestCase):
    def test_red_with_and_without_a_position(self):
        for held in (True, False):
            with self.subTest(held=held):
                r, b, _, data = make(utc(9, 40))
                if held:
                    r.run(max_minutes=40)
                b.account = lambda: {"status": "ACTIVE", "trading_blocked": True}
                again, *_ = make(None, broker=b, data=data)
                again.run(max_minutes=400)
                self.assertTrue(again.failed)
                self.assertIn("account_blocked", kinds(again))
                self.assertEqual("leftover_position" in kinds(again), held)
                self.assertEqual(len(calls(b, "entry")), int(held))


class Splits(unittest.TestCase):
    """Yesterday 49 shares were held at 100; today the stock is split 2:1 and the feed halves the past."""

    def session(self, raw):
        traded = history(quiet)
        now = [Bar(b.symbol, b.ts, b.open / 2, b.high / 2, b.low / 2, b.close / 2, b.volume * 2) for b in traded]
        today = [b for b in now if b.ts.date() == TODAY]
        r, b, *_ = make(utc(9, 40), data=now)
        preload(b, [(utc(11, 0, 30, TODAY - timedelta(days=2)), 1, 49, 100.0, 100.1, 30)])
        if raw:
            r.raw_fn = raw([x for x in traded if x.ts.date() < TODAY] + today)
        r.run(max_minutes=400)
        return r

    def test_the_fault_without_traded_prices(self):
        self.assertIn("risk_halt", kinds(self.session(None)))

    def test_no_phantom_loss(self):
        r = self.session(lambda bars: lambda s, a, z: bars)
        self.assertNotIn("risk_halt", kinds(r))
        self.assertEqual((first(r, "book")["pnl_total"], first(r, "book")["halted"]), (4.9, False))

    def test_incomplete_traded_prices_block_entries_and_end_flat(self):
        r = self.session(lambda bars: lambda s, a, z: bars[50:])
        self.assertIn("warm_up_unreadable", r.blocks)
        self.assertNotIn("entry", kinds(r))

    def test_one_failed_read_is_repeated(self):
        def flaky(bars):
            left = [RuntimeError("HTTP 500")]

            def read(*_):
                if left:
                    raise left.pop()
                return bars
            return read
        r = self.session(flaky)
        self.assertNotIn("warm_up_unreadable", r.blocks)
        self.assertFalse(first(r, "book")["halted"])

    def test_the_request_asks_for_traded_prices(self):
        urls = []
        for raw in (False, True):
            paper.live_bars("QQQ", utc(9, 30), utc(16, 0), "PK", "s", getter=lambda u, h: urls.append(u) or {"bars": {}}, raw=raw)
        self.assertEqual([("adjustment=all" in u, "adjustment=raw" in u) for u in urls], [(True, False), (False, True)])


class Measures(unittest.TestCase):
    def test_a_cancelled_order_that_filled_in_part_is_audited(self):
        o = {"client_order_id": "p-e-1", "type": "market", "side": "buy", "symbol": "QQQ", "qty": "8", "filled_qty": "5", "filled_avg_price": "600.1",
             "status": "canceled", "submitted_at": "2026-12-23T15:00:00Z", "filled_at": None, "updated_at": "2026-12-23T15:00:09Z", "legs": []}
        (r,) = fills.audit([o, {**o, "client_order_id": "p-e-2", "filled_qty": "0", "filled_avg_price": None}], "p", lambda *a: (599.9, 600.1), lambda *a: 600.0)
        self.assertEqual((r["qty"], r["vs_touch_bps"]), (5.0, 0.0))
        self.assertIsNone(r["latency_s"])                    # updated_at is the cancel, not the fill

    def test_only_calibrated_costs_can_name_a_candidate(self):
        good = {"trades": 200, "dsr": .99, "avg_r": .1, "profit_factor": 1.5, "total_return": .1}
        with mock.patch.object(ev, "summarize", lambda *a, **k: good):
            said = [ev.evaluate(synthetic(25), costs=c, from_day=22)["verdict"] for c in (DYNAMIC, NBBO, CostModel(), None, ev.ZERO)]
        self.assertEqual(said, ["candidate_for_paper_trading"] * 2 + ["fixed_costs_only"] * 3)

    def test_a_fold_without_a_training_trade(self):
        class Never(Strategy):
            def __init__(self, a):
                pass

            def on_bar(self, bar, position):
                return []
        r = walk_forward(synthetic(12), 5, 3, strategy_factory=Never, grid={"a": [1]})
        self.assertIsNone(r["in_sample_minus_oos_avg_r"])
        self.assertEqual(r["verdict"], "insufficient_evidence")

    @unittest.skipUnless(np, "needs numpy")
    def test_drawdown_counts_from_the_starting_equity(self):
        from trading.leverage import simulate
        r = simulate(np.full(300, -0.002), levels=(1,), paths=10)["1x"]
        self.assertAlmostEqual(r["maxdd_median"], 1 - .998 ** 252, places=4)
        r = simulate(np.full(300, -0.5), levels=(4,), paths=10)["4x"]        # ruined on the first day
        self.assertEqual((r["maxdd_median"], r["p_dd_50"], r["p_ruin"]), (1.0, 1.0, 1.0))


if __name__ == "__main__":
    unittest.main()
