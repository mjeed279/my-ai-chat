"""The audit notes on the research engine (2026-12-24): one minute with several symbols, sizes at the
full price, volume, costs, incomplete or mixed-up data files, ORB, statistics."""
import contextlib
import io
import json
import math
import os
import random
import subprocess
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from unittest import mock

from tests.trading.helpers import Script, bars
from trading import Backtester, CostModel, RiskLimits, compare_feeds, data, fetch, metrics
from trading import run as cli
from trading.alpaca_data import fetch_bars, to_session_rows, write_csv
from trading.atomic import write_json, write_text
from trading.costs import DYNAMIC, NBBO
from trading.data import DataError, load_csv, synthetic, validate
from trading.execution import by_range, study, trade_one
from trading.models import Bar, Position, Signal, Trade
from trading.strategy import OpeningRangeBreakout, RandomEntry, Strategy

try:
    import numpy as np
    from trading import confirm, scanner_data
except ImportError:
    np = None

FREE = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)
LOOSE = RiskLimits(risk_per_trade=0.01, max_position_frac=1.0, max_daily_loss_frac=1, max_drawdown_frac=1, min_stop_bps=0, allow_short=True)
T0 = datetime(2026, 1, 5, 9, 40)
NAN = math.nan


def lim(**kw):
    return RiskLimits(**{**LOOSE.__dict__, **kw})


def one(sym, i, o, h=None, l=None, c=None, v=1e6, t0=T0):  # noqa: E741
    c = o if c is None else c
    return Bar(sym, t0 + timedelta(minutes=i), o, max(o, c) if h is None else h, min(o, c) if l is None else l, c, v)


class Plan(Strategy):
    """{(symbol, minute): signal}"""

    def __init__(self, plan):
        self.plan, self.fills = plan, []

    def on_bar(self, bar, position):
        s = self.plan.get((bar.symbol, int((bar.ts - T0).total_seconds() // 60)))
        return [s] if s else []

    def on_fill(self, signal, qty):
        self.fills.append((signal.symbol, qty))


class SameMinute(unittest.TestCase):
    """A holds a position. B enters at the open of minute 3. Nothing A does later in minute 3 may matter."""

    def quantity(self, a3, first="A", second="B", **kw):
        rows = [one(first, i, 100) for i in range(3)] + [a3(first)] + [one(second, i, 50) for i in range(5)] + [one(first, 4, 100)]
        plan = Plan({(first, 0): Signal(first, 1, stop=99), (second, 2): Signal(second, 1, stop=49)})
        res = Backtester(plan, lim(max_position_frac=0.5, max_gross_frac=3, **kw), FREE).run(rows)
        return {s: q for s, q in plan.fills}.get(second), res

    def test_another_symbols_close_high_and_low_do_not_change_the_size(self):
        cases = [lambda s: one(s, 3, 100), lambda s: one(s, 3, 100, c=140), lambda s: one(s, 3, 100, c=99.5),
                 lambda s: one(s, 3, 100, l=98.0, c=100), lambda s: one(s, 3, 100, h=150)]
        for names in (("A", "B"), ("B", "A")):                       # and the alphabet does not matter either
            self.assertEqual({self.quantity(c, *names)[0] for c in cases}, {1000})

    def test_an_open_exit_frees_capital_whatever_the_name(self):
        for x, y in (("A", "B"), ("B", "A")):
            plan = Plan({(x, 0): Signal(x, 1, stop=99), (x, 2): Signal(x, 0), (y, 2): Signal(y, 1, stop=99)})
            res = Backtester(plan, lim(risk_per_trade=1), FREE).run([one(s, i, 100) for s in "AB" for i in range(5)])
            self.assertEqual([t.symbol for t in res.trades], [x, y])

    def test_a_loss_taken_at_the_open_blocks_the_entry_of_the_same_minute(self):
        rows = [one("A", i, 100 if i < 3 else 90) for i in range(5)] + [one("B", i, 50) for i in range(5)]
        plan = Plan({("A", 0): Signal("A", 1, stop=80), ("A", 2): Signal("A", 0), ("B", 2): Signal("B", 1, stop=49)})
        res = Backtester(plan, lim(risk_per_trade=0.05, max_daily_loss_frac=0.01), FREE).run(rows)
        self.assertEqual([t.symbol for t in res.trades], ["A"])
        self.assertEqual(res.rejections["halted_daily_loss"], 1)

    def test_a_gap_over_the_stop_counts_before_the_entry_of_the_same_minute(self):
        rows = [one("A", i, 100 if i < 3 else 90) for i in range(5)] + [one("B", i, 50) for i in range(5)]
        plan = Plan({("A", 0): Signal("A", 1, stop=95), ("B", 2): Signal("B", 1, stop=49)})
        res = Backtester(plan, lim(risk_per_trade=0.05, max_daily_loss_frac=0.01), FREE).run(rows)
        self.assertEqual([(t.symbol, t.exit_reason) for t in res.trades], [("A", "stop_gap")])
        self.assertEqual(res.rejections["halted_daily_loss"], 1)

    def test_an_old_price_is_not_equity(self):
        for gap, reason in ((2, 0), (3, 1), (12, 1)):              # one missing bar is accepted, two are not (five minutes were)
            rows = [one("A", i, 100) for i in (0, 1, 2, 2 + gap + 2)] + [one("B", i, 50) for i in range(20)]
            plan = Plan({("A", 0): Signal("A", 1, stop=99), ("B", 1 + gap): Signal("B", 1, stop=49)})
            res = Backtester(plan, lim(max_position_frac=0.5), FREE).run(rows)
            self.assertEqual(res.rejections["stale_marks"], reason)

    def test_a_symbol_without_a_bar_leaves_at_its_next_open_not_at_an_old_price(self):
        t0 = datetime(2026, 1, 5, 15, 50)
        def go(last):
            rows = [one("B", i, 50, t0=t0) for i in range(10)] + [one("A", i, 100, t0=t0) for i in range(3)] + last
            s = Script({0: Signal("A", 1, stop=80)})
            s.on_bar = lambda bar, p, f=s.on_bar: [x for x in f(bar, p) if x.symbol == bar.symbol]
            return Backtester(s, lim(entry_end=time(16)), FREE).run(rows)
        res = go([one("A", 8, 91, t0=t0)])                          # flat at 15:55; A trades again at 15:58
        self.assertEqual([(t.exit_price, t.exit_ts.minute, t.exit_reason) for t in res.trades], [(91, 58, "end_of_day")])
        self.assertEqual(res.forced_exits, 0)
        self.assertEqual(go([]).forced_exits, 1)                    # never again: closed at the old price, and said so


class FullPrice(unittest.TestCase):
    def test_notional_and_risk_caps_hold_after_impact(self):
        costs = CostModel(spread_range_frac=0.3, impact_coef=2.0)
        for side in (1, -1):
            for stop in (0.002, 0.03):
                L = lim(max_position_frac=0.25, risk_per_trade=0.0025)
                rows = [one("T", i, 100, 100.4, 99.6, v=3000) for i in range(2)]
                s = Script({0: Signal("T", side, stop=100 * (1 - side * stop) - side * 0.4)})
                t = Backtester(s, L, costs).run(rows).trades[0]
                self.assertLessEqual(t.qty * t.entry_price, 25_000)
                self.assertLessEqual(t.risk_amount, 250)
                self.assertGreater(t.qty, 1)

    def test_fixed_costs_and_default_volume_limit_change_nothing(self):
        bars_ = synthetic(20, seed=3)
        runs = [Backtester(RandomEntry(seed=3), RiskLimits(allow_short=True), CostModel(), max_participation=p).run(bars_) for p in (1.0, None)]
        self.assertEqual(runs[0].trades, runs[1].trades)
        self.assertEqual((runs[0].partial_fills, runs[0].forced_exits), (0, 0))


class Volume(unittest.TestCase):
    def go(self, vols, plan, rows=None, **kw):
        rows = rows or [(100,) * 4] * len(vols)
        b = [Bar("T", T0 + timedelta(minutes=i), *r, v) for i, (r, v) in enumerate(zip(rows, vols))]
        return Backtester(Script(plan), LOOSE, FREE, **{"max_participation": 1.0, **kw}).run(b)      # the mechanics; the default share is tested below

    def test_an_entry_gets_what_the_bar_has(self):
        res = self.go([5000, 300, 5000], {0: Signal("T", 1, stop=99)})
        self.assertEqual((res.trades[0].qty, res.partial_fills), (300, 1))
        res = self.go([5000, 3000, 5000], {0: Signal("T", 1, stop=99)}, max_participation=0.1)
        self.assertEqual(res.trades[0].qty, 300)
        self.assertEqual(self.go([5000, 300, 5000], {0: Signal("T", 1, stop=99)}, max_participation=None).trades[0].qty, 1000)

    def test_no_volume_no_fill_and_unknown_volume_is_counted(self):
        res = self.go([5000, 0, 5000], {0: Signal("T", 1, stop=99)})
        self.assertEqual((res.trades, res.rejections["no_volume"]), ([], 1))
        res = self.go([5000, NAN, 5000], {0: Signal("T", 1, stop=99)})
        self.assertEqual((res.trades[0].qty, res.unknown_volume_fills), (1000, 1))
        self.assertEqual(metrics.summarize(res)["unknown_volume_fills"], 1)

    def test_a_stop_in_thin_minutes_is_filled_over_several_bars(self):
        rows = [(100,) * 4, (100,) * 4, (98,) * 4, (97,) * 4, (96,) * 4, (95,) * 4]
        res = self.go([5000, 5000, 200, 300, 5000, 5000], {0: Signal("T", 1, stop=99)}, rows)
        (t,) = res.trades
        self.assertEqual((t.qty, t.exit_reason, t.exit_ts.minute), (1000, "stop_gap", 44))
        self.assertAlmostEqual(t.exit_price, (200 * 98 + 300 * 97 + 500 * 96) / 1000)
        self.assertAlmostEqual(res.equity_curve[-1][1], 100_000 + t.net_pnl)
        self.assertEqual((res.partial_fills, res.forced_exits), (2, 0))

    def test_the_rest_of_a_gap_leaves_at_the_next_open_though_the_price_has_come_back(self):
        """Real IEX bars of 2024-2026 ended the engine here: the stop was no longer hit, so there was no price for the rest."""
        for side, stop, low in ((1, 99, 98), (-1, 101, 102)):
            rows = [(100,) * 4, (100,) * 4, (low,) * 4, (100,) * 4, (100,) * 4]
            res = self.go([5000, 5000, 200, 5000, 5000], {0: Signal("T", side, stop=stop)}, rows)
            self.assertEqual([(abs(t.qty), t.exit_reason, t.exit_ts.minute) for t in res.trades], [(1000, "stop_gap", 43)])
            self.assertAlmostEqual(res.trades[0].exit_price, (200 * low + 800 * 100) / 1000)

    def test_the_rest_of_a_target_keeps_resting(self):
        rows = [(100,) * 4, (100,) * 4, (100, 103, 100, 101), (101,) * 4, (101, 103, 101, 102), (102,) * 4]
        res = self.go([5000, 5000, 400, 5000, 5000, 5000], {0: Signal("T", 1, stop=99, target=102)}, rows)
        self.assertEqual([(t.qty, t.exit_price, t.exit_reason, t.exit_ts.minute) for t in res.trades], [(1000, 102, "target", 44)])

    def test_the_last_bar_closes_everything_and_says_so(self):
        res = self.go([5000, 5000, 10], {0: Signal("T", 1, stop=99)})
        self.assertEqual((res.trades[0].qty, res.forced_exits), (1000, 1))

    def test_money_is_conserved_with_many_partial_fills(self):
        res = Backtester(RandomEntry(seed=5), RiskLimits(allow_short=True), DYNAMIC, max_participation=0.03).run(synthetic(8, seed=5))
        self.assertGreater(res.partial_fills, 50)
        self.assertAlmostEqual(res.equity_curve[-1][1], 100_000 + sum(t.net_pnl for t in res.trades), places=6)

    def test_the_queue_is_bounded_by_two_runs(self):
        rows = [(100,) * 4, (100,) * 4, (100, 102, 100, 101), (101,) * 4]
        got = [self.go([5000] * 4, {0: Signal("T", 1, stop=99, target=102)}, rows, touch_targets=x).trades[0].exit_reason for x in (False, True)]
        self.assertEqual(got, ["end_of_day", "target"])

    def test_impossible_share(self):
        for p in (0, -1, 1.5):
            with self.assertRaises(ValueError):
                Backtester(Script({}), max_participation=p)


class Border(unittest.TestCase):
    def test_the_engine_refuses_doubled_disordered_and_impossible_bars(self):
        a, b = bars([(100,) * 4] * 2)
        for bad in ([a, a], [b, a], [a, Bar("T", b.ts, 100, 100, 100, 100, -1)], [a, Bar("T", b.ts, 100, 100, 100, 100, math.inf)],
                    [Bar("T", b.ts, NAN, 100, 100, 100, 1)]):
            with self.assertRaises(DataError):
                Backtester(Script({}), LOOSE, FREE).run(bad)
        Backtester(Script({}), LOOSE, FREE).run([a, b, one("A", 0, 5), one("A", 1, 5)])     # symbols one after the other are fine

    def test_unknown_volume_is_not_zero(self):
        self.assertTrue(math.isnan(Bar("T", T0, 1, 1, 1, 1).volume))
        validate([Bar("T", T0, 1, 1, 1, 1)])
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.csv")
            write_text(p, "timestamp,open,high,low,close,volume\n2026-01-05T09:30:00,1,1,1,1,\n2026-01-05T09:31:00,1,1,1,1,0\n")
            v = [b.volume for b in load_csv(p, "T")]
            self.assertTrue(math.isnan(v[0]) and v[1] == 0)
            rows = to_session_rows([{"t": f"2026-01-05T14:3{i}:00Z", "o": 1, "h": 1, "l": 1, "c": 1, **x} for i, x in enumerate(({}, {"v": None}, {"v": 0}))])
            write_csv(p, "T", rows)
            self.assertEqual([math.isnan(b.volume) for b in load_csv(p)], [True, True, False])

    def test_models(self):
        self.assertEqual([Position("A", q, 1, 1, None, T0, 0, "").side for q in (-3, 0, 3)], [-1, 0, 1])
        ok = dict(symbol="A", side=1, qty=1, entry_ts=T0, exit_ts=T0, entry_price=1.0, exit_price=1.0, fees=0.0, net_pnl=0.0, risk_amount=0.0, exit_reason="", reason="")
        Trade(**ok)
        for bad in (dict(side=0), dict(qty=0), dict(exit_price=NAN), dict(entry_price=0.0), dict(net_pnl=math.inf), dict(exit_ts=T0 - timedelta(minutes=1))):
            with self.assertRaises(ValueError):
                Trade(**{**ok, **bad})

    def test_a_signal_with_nan_is_refused(self):
        for s in (Signal("T", 1, stop=90, target=NAN), Signal("T", 1, stop=NAN), Signal("T", 2, stop=90)):
            res = Backtester(Script({0: s}), LOOSE, FREE).run(bars([(100,) * 4] * 4))
            self.assertEqual((res.trades, res.rejections["bad_signal"]), ([], 1))


class Costs(unittest.TestCase):
    def bar(self, v, h=101.0, l=99.0):  # noqa: E741
        return Bar("A", T0, 100, h, l, 100, v)

    def test_impact_never_falls_when_volume_does(self):
        c = [DYNAMIC.cost_bps(self.bar(v), 500) for v in (0, 1, 10, 1e3, 1e6)]
        self.assertEqual(c, sorted(c, reverse=True))
        self.assertGreater(DYNAMIC.cost_bps(self.bar(NAN), 500), DYNAMIC.cost_bps(self.bar(1e6), 500))
        self.assertGreater(DYNAMIC.cost_bps(self.bar(0, 100, 100), 500), DYNAMIC.cost_bps(self.bar(0, 100, 100), 0))

    def test_the_cap_does_not_hide_impact(self):
        small, large = (DYNAMIC.cost_bps(self.bar(1000), q) for q in (1000, 4000))
        self.assertGreater(large, 100)
        self.assertGreater(large, small)
        self.assertGreater(CostModel(impact_coef=9.0).market_fill(-1, 100, self.bar(1), 10 ** 6), 0)

    def test_negative_costs_are_refused(self):
        for kw in (dict(half_spread_bps=-1), dict(slippage_bps=-.1), dict(sec_fee_rate=-1e-6), dict(taf_per_share=NAN), dict(volume_scale=0),
                   dict(impact_coef=-1), dict(max_cost_bps=math.inf), dict(commission_per_share=-1)):
            with self.assertRaises(ValueError):
                CostModel(**kw)

    def test_dated_fees(self):
        c = CostModel(dated_fees=True)
        for day, sec, taf, most in ((date(2020, 2, 17), 20.7, .000166, 8.3), (date(2025, 5, 13), 27.8, .000166, 8.3), (date(2025, 5, 14), 0, .000166, 8.3),
                                    (date(2026, 4, 3), 0, .000195, 9.79), (date(2026, 4, 4), 20.6, .000195, 9.79)):
            self.assertAlmostEqual(c.on(day).fees(-1, 10, 100), sec / 1e6 * 1000 + taf * 10)
            self.assertAlmostEqual(c.on(day).fees(-1, 10 ** 6, 1) - sec, most)
        fixed = CostModel(dated_fees=False)                         # dated is the default since 2026-12-25; a model can still refuse it
        self.assertIs(fixed.on(date(2026, 1, 5)), fixed)
        self.assertEqual(NBBO.on(date(2026, 1, 5)).sec_fee_rate, 0)
        fees = [Backtester(Script({0: Signal("T", 1, stop=90)}), LOOSE, CostModel(dated_fees=x)).run(bars([(100,) * 4] * 3)).trades[0].fees for x in (False, True)]
        self.assertLess(fees[1], fees[0])                           # January 2026: no SEC fee

    @unittest.skipUnless(np, "needs numpy")
    def test_the_table_is_the_registered_one_and_the_confirmation_can_cap_the_taf(self):
        from trading.costs import SEC_PER_MILLION
        cfg = confirm.load_prereg("qqq-2016-2023")["costs"]
        with open(os.path.join(confirm.PREREG, "batch1b.json"), encoding="utf-8") as f:
            later = json.load(f)["sec_fee_usd_per_million_after_2023"]
        self.assertEqual([[str(d), r] for d, r in SEC_PER_MILLION], cfg["sec_fee_usd_per_million"] + later)
        full, capped = confirm.DatedCosts(cfg), confirm.DatedCosts({**cfg, "taf_max": 8.3})
        full.day = capped.day = date(2020, 6, 1)
        self.assertAlmostEqual(full.fees(-1, 10 ** 6, 1) - capped.fees(-1, 10 ** 6, 1), 166 - 8.3)
        self.assertGreater(full.cost_bps(self.bar(0), 100), full.cost_bps(self.bar(1e6), 100))
        with self.assertRaises(ValueError):
            confirm.DatedCosts({**cfg, "slippage_bps": -1})


class Impact(unittest.TestCase):
    def test_less_volume_never_costs_less(self):
        from trading.costs import impact_bps
        c = [impact_bps(1.0, 10, 1, 1000, v) for v in (1e6, 100, 1, .5, .001, 0)]
        self.assertEqual(c, sorted(c))


class Execution(unittest.TestCase):
    def test_a_spread_that_moves_with_the_range(self):
        hs = by_range(1.0, 0.1)
        self.assertEqual([round(hs(one("A", 0, 100, 100 + x, 100 - x)), 6) for x in (.01, 1)], [1.0, 20.0])
        s = [one("A", i, 100, 101, 99) for i in range(10)]
        self.assertAlmostEqual(trade_one(s, 0, 1, "market", 3, hs, 0, 1), trade_one(s, 0, 1, "market", 3, 20.0, 0, 1))
        self.assertLess(trade_one(s, 0, 1, "market", 3, hs, 0, 1), trade_one(s, 0, 1, "market", 3, 1.0, 0, 1))

    def test_first_and_last_place_in_the_queue(self):
        s = [one("A", 0, 100), one("A", 1, 100, 100, 99.99)] + [one("A", i, 100) for i in range(2, 10)]      # touches the bid, no more
        self.assertIsNone(trade_one(s, 0, 1, "passive", 3, 1.0, 0.0, 1))
        self.assertIsNotNone(trade_one(s, 0, 1, "passive_touch", 3, 1.0, 0.0, 1))
        r = {(x["order"], x["window_min"]): x["fill_rate"] for x in study(synthetic(3, seed=1), .5, horizons=(5,))}
        self.assertGreaterEqual(r[("passive_touch", 1)], r[("passive", 1)])

    def test_the_command_reports_three_spreads(self):
        from trading import execution
        with tempfile.TemporaryDirectory() as d:
            write_rows(os.path.join(d, "QQQ.csv"), synthetic(2, symbol="QQQ"))
            write_json(os.path.join(d, "cal.json"), {"QQQ": {"half_spread_bps": {"p50": .2, "p90": .5}, "spread_over_range": {"p50": .05}}})
            with contextlib.redirect_stdout(io.StringIO()):
                execution.main(["--csv-dir", d, "--symbols", "QQQ", "--calibration", os.path.join(d, "cal.json"), "--out", os.path.join(d, "out.json")])
            with open(os.path.join(d, "out.json"), encoding="utf-8") as f:
                r = json.load(f)["QQQ"]
        net = [next(x for x in r[k] if x["order"] == "market" and x["h_min"] == 5)["net_bps_per_decision"] for k in ("rows", "p90")]
        self.assertAlmostEqual(net[0] - net[1], 0.6, places=2)
        self.assertTrue(r["range"])


def write_rows(path, bs):
    write_csv(path, bs[0].symbol, [{"timestamp": b.ts.isoformat(), "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume} for b in bs])


def wire(bs):
    """Bars as the feed sends them (January: New York is UTC-5)."""
    return [{"t": (b.ts + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "o": b.open, "h": b.high, "l": b.low, "c": b.close, "v": b.volume} for b in bs]


class Fetch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "SPY.csv")
        self.week = synthetic(5, symbol="SPY", seed=1)               # 5-9 January 2026

    def go(self, bs, *more, feed="sip"):
        self.err = io.StringIO()
        with mock.patch.dict("os.environ", {"ALPACA_PAPER_KEY_ID": "PKX", "ALPACA_PAPER_SECRET": "s"}), \
             mock.patch.object(fetch, "fetch_bars", return_value={"SPY": wire(bs)}), \
             contextlib.redirect_stdout(io.StringIO()) as self.out, contextlib.redirect_stderr(self.err):
            return fetch.main(["--symbols", "SPY", "--start", "2026-01-05", "--end", "2026-01-09", "--feed", feed, "--out", self.dir.name, *more])

    def test_a_complete_week_is_saved_with_its_record(self):
        self.assertEqual(self.go(self.week), 0)
        r = data.record(self.path)
        self.assertEqual((r["feed"], r["bars"], r["gaps"]["sessions"], r["gaps"]["missing"]), ("sip", 1950, 5, []))
        self.assertEqual(r["sha256"], data.fingerprint(self.path))
        self.assertEqual(len(load_csv(self.path)), 1950)
        self.assertEqual(sorted(os.listdir(self.dir.name)), ["SPY.csv", "SPY.csv.meta.json"])

    def test_a_missing_session_is_not_saved(self):
        holes = [b for b in self.week if b.ts.day != 7]
        self.assertEqual(self.go(holes), 1)
        self.assertIn("2026-01-07", self.err.getvalue())
        self.assertEqual(os.listdir(self.dir.name), [])
        self.assertEqual(self.go(holes, "--allow-gaps"), 0)
        self.assertEqual(data.record(self.path)["gaps"]["missing"], ["2026-01-07"])

    def test_exactly_the_known_gaps_may_be_missing(self):
        holes = [b for b in self.week if b.ts.day != 7]
        self.assertEqual(self.go(holes, "--known-gaps", "2026-01-07", feed="iex"), 0)
        r = data.record(self.path)
        self.assertEqual((r["known_gaps"], r["gaps"]["missing"]), (["2026-01-07"], ["2026-01-07"]))
        before = data.fingerprint(self.path)
        for bs, days in ((self.week, "2026-01-07"),                                       # it is there after all
                         (holes, "2026-01-07,2026-01-08"), (holes, "2026-01-07,2025-03-10"),  # one is there; one is outside the period
                         ([b for b in holes if b.ts.day != 8], "2026-01-07"), (holes, "2026-01-08")):   # another one is missing
            self.assertEqual(self.go(bs, "--known-gaps", days, feed="iex"), 1, days)
        self.assertEqual(data.fingerprint(self.path), before)
        for bad in (["--known-gaps", "soon"], ["--known-gaps", "2026-01-07", "--allow-gaps"]):
            with self.assertRaises(SystemExit):
                self.go(holes, *bad)

    def test_the_workflows_name_the_gap_of_iex_and_nothing_else(self):
        """Their own shell lines, run with a stand-in for python."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(data.__file__)))
        for name in ("trading-research", "strategy-eval", "research-study"):
            with open(os.path.join(root, ".github", "workflows", name + ".yml"), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("--allow-gaps", text)
            lines = [x.strip() for x in text.splitlines()]
            for i, x in enumerate(lines):
                if "-m trading.fetch" not in x:
                    continue
                for feed, start, want in (("iex", "2024-01-01", True), ("iex", "2025-03-10", True), ("iex", "2025-03-11", False), ("sip", "2024-01-01", "--feed iex" in x)):
                    said = subprocess.run(["bash", "-euc", 'python() { echo "$@"; }; ' + lines[i - 1] + "\n" + x], capture_output=True, text=True, check=True,
                                          env={**os.environ, "FEED": feed, "START": start, "SYMBOLS": "SPY"}).stdout
                    self.assertEqual("--known-gaps 2025-03-10" in said, want, (name, feed, start))

    def test_missing_minutes_are_reported_and_half_a_session_is_refused(self):
        self.assertEqual(self.go([b for b in self.week if not (b.ts.day == 7 and b.ts.hour == 12)]), 0)
        self.assertIn("2026-01-07: 330 of 390 minutes", self.out.getvalue())
        self.assertEqual(data.record(self.path)["gaps"]["missing_minutes"], 60)
        cut = [b for b in self.week if not (b.ts.day == 7 and b.ts.hour > 11)]
        self.assertEqual((self.go(cut), self.go(cut, feed="iex", *["--replace"])), (1, 0))       # IEX prints no bar without a trade

    def test_broken_bars_are_never_saved(self):
        for bad in (self.week + self.week[-1:], self.week[1:] + self.week[:1]):
            self.assertEqual(self.go(bad, "--allow-gaps"), 1)
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_feeds_do_not_overwrite_each_other(self):
        self.assertEqual((self.go(self.week), self.go(self.week)), (0, 0))      # the same feed may be refreshed
        before = data.fingerprint(self.path)
        self.assertEqual(self.go(self.week[:-1], feed="iex"), 1)
        self.assertEqual(data.fingerprint(self.path), before)
        self.assertEqual(self.go(self.week, "--replace", feed="iex"), 0)
        self.assertEqual(data.record(self.path)["feed"], "iex")
        os.unlink(self.path + ".meta.json")                                      # of unknown origin
        self.assertEqual(self.go(self.week), 1)

    def test_a_changed_file_is_not_the_recorded_one(self):
        self.go(self.week)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("2026-01-12T09:30:00,1,1,1,1,1,SPY\n")
        with self.assertRaises(DataError):
            load_csv(self.path)

    def test_a_feed_is_not_compared_with_itself(self):
        self.go(self.week)
        with self.assertRaises(DataError):
            compare_feeds.main(["--iex-dir", self.dir.name, "--sip-dir", self.dir.name, "--symbols", "SPY"])

    def test_the_command_line_run_names_the_gaps_of_a_csv(self):
        write_rows(self.path, [b for b in self.week if b.ts.day != 7])
        with contextlib.redirect_stdout(io.StringIO()):
            out = cli.main(["--csv", self.path, "--symbol", "SPY"])
        self.assertEqual(out["data_gaps"]["SPY"]["missing"], ["2026-01-07"])

    def test_a_page_token_that_comes_back_raises(self):
        for tokens in (["a", "a"], ["a", "b", "a"]):
            left = list(tokens)
            with self.assertRaises(RuntimeError):
                fetch_bars(["SPY"], "a", "b", "PKX", "s", getter=lambda u, h: {"bars": {}, "next_page_token": left.pop(0)})


class Calendar(unittest.TestCase):
    def test_the_rules_are_the_exchange_calendar(self):
        with open(data.CALENDAR, encoding="utf-8") as f:
            off = {date.fromisoformat(d) for d in json.load(f)["holidays"]}
        for y in range(2016, 2027):
            self.assertEqual({d for d in off if d.year == y} ^ data._nyse(y), {d for d in (date(2018, 12, 5), date(2025, 1, 9)) if d.year == y}, y)   # two days of mourning

    def test_after_the_stored_calendar(self):
        d = data.trading_days(date(2026, 12, 24), date(2027, 1, 4))
        self.assertEqual([x.day for x in d], [24, 28, 29, 30, 31, 4])


class Atomic(unittest.TestCase):
    def test_a_failure_leaves_the_old_file_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "a.json")
            write_json(p, {"a": 1}, indent=1)
            with self.assertRaises(TypeError):
                write_json(p, {"a": object()})
            for broken in ("os.replace", "os.fsync"):
                with mock.patch(broken, side_effect=OSError("disk full")), self.assertRaises(OSError):
                    write_text(p, "half")
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"a": 1})
            self.assertEqual(os.listdir(os.path.dirname(p)), ["a.json"])


class ORB(unittest.TestCase):
    def day(self, closes, skip=()):
        t0 = datetime(2026, 1, 5, 9, 30)
        return [one("T", i, c, c + .1, c - .1, t0=t0) for i, c in enumerate(closes) if i not in skip]

    def signals(self, bs, orb=None, filled=False):
        orb, out = orb or OpeningRangeBreakout(minutes=5), []
        for b in bs:
            for s in orb.on_bar(b, None):
                out.append(b.ts.minute)
                if filled:
                    orb.on_fill(s, 1)
        return out

    def test_an_incomplete_range_is_no_range(self):
        up = [100] * 5 + [101]
        self.assertEqual(self.signals(self.day(up)), [35])
        for i in range(5):
            self.assertEqual(self.signals(self.day(up, skip=(i,))), [])
        self.assertEqual(self.signals(self.day(up, skip=(2,)), OpeningRangeBreakout(minutes=5, min_bars=4)), [35])

    def test_only_a_fill_uses_up_the_day(self):
        path = [100] * 5 + [101, 102, 100, 101, 100, 101]
        self.assertEqual(self.signals(self.day(path)), [35, 38, 40])           # refused: the next fresh break counts
        self.assertEqual(self.signals(self.day(path), filled=True), [35])

    def test_in_the_engine(self):
        path = [100] * 5 + [101, 101, 100, 101, 101, 100, 101, 101]
        res = Backtester(OpeningRangeBreakout(minutes=5), lim(entry_start=time(9, 37)), FREE).run(self.day(path))
        self.assertEqual((res.rejections["outside_window"], len(res.trades), res.trades[0].entry_ts.minute), (1, 1, 39))


class Statistics(unittest.TestCase):
    def test_daily_returns(self):
        at = lambda d, e: (datetime(2026, 1, d, 16), e)  # noqa: E731
        self.assertEqual(metrics.daily_returns([at(5, 50.0), at(6, 0.0), at(7, 0.0), at(8, 10.0)], 100.0), [-.5, -1.0, 0.0, 0.0])
        with self.assertRaises(ValueError):
            metrics.daily_returns([at(6, 1.0), at(5, 1.0)], 1.0)
        with self.assertRaises(ValueError):
            metrics.daily_returns([], 0.0)

    def test_serial_correlation_lowers_confidence_and_never_raises_it(self):
        rng = random.Random(1)
        e = [rng.gauss(0, .01) for _ in range(800)]
        ar, x = [], 0.0
        for v in e:
            x = .5 * x + v
            ar.append(x)
        self.assertGreater(metrics.variance_inflation(ar), 2)                 # true value 3
        self.assertLess(metrics.variance_inflation(e), 1.4)
        self.assertEqual(metrics.variance_inflation([.01, -.01] * 100), 1.0)

    def test_false_alarms_on_correlated_noise(self):
        def alarms(inflation):
            n = 0
            with mock.patch.object(metrics, "variance_inflation", inflation):
                for seed in range(300):
                    rng, x, r = random.Random(seed), 0.0, []
                    for _ in range(250):
                        x = .5 * x + rng.gauss(0, .01)
                        r.append(x)
                    n += metrics.probabilistic_sharpe(r) > .95
            return n / 300
        self.assertGreater(alarms(lambda r: 1.0), .12)                        # 5% was promised
        self.assertLess(alarms(metrics.variance_inflation), .10)


@unittest.skipUnless(np, "needs numpy")
class Scanner(unittest.TestCase):
    def test_a_page_token_that_comes_back_raises(self):
        class C:
            def get(self, url):
                return {"bars": {}, "corporate_actions": {}, "next_page_token": "x"}
        with self.assertRaises(RuntimeError):
            scanner_data.actions(C(), "t", "a", "b")
        with self.assertRaises(RuntimeError):
            scanner_data.bars(C(), ["A"], "a", "b", "1Day", "sip")

    def test_a_bar_that_comes_twice_raises(self):
        pages = [{"bars": {"A": [{"t": "1"}]}, "next_page_token": "x"}, {"bars": {"A": [{"t": "1"}]}}]

        class C:
            def get(self, url):
                return pages.pop(0)
        with self.assertRaises(RuntimeError):
            scanner_data.bars(C(), ["A"], "a", "b", "1Day", "sip")

    def test_more_than_five_renames(self):
        rows = [{"old_symbol": f"T{chr(65 + i)}", "new_symbol": f"T{chr(66 + i)}", "process_date": f"2026-01-{10 + i}"} for i in range(8)]
        w = scanner_data.Identity({"name_changes": rows + [{"old_symbol": "ZZ", "new_symbol": "ZY"}]})
        self.assertEqual(w.owner("TI", "2026-02-01", "2026-01-05"), "TA")
        self.assertEqual(w.unread, 1)

    def test_a_split_the_price_denies(self):
        days = [f"2026-01-{i:02d}" for i in range(1, 21)]
        bar = lambda p: {"o": p, "h": p + 1, "l": p - 1, "c": p, "v": 3_000_000}  # noqa: E731
        raw = {"TRUE": {d: bar(80 if d < days[10] else 20) for d in days}, "FALSE": {d: bar(80) for d in days}, "TWICE": {d: bar(80 if d < days[10] else 20) for d in days}}
        row = lambda s, n: {"symbol": s, "new_rate": n, "old_rate": 1, "ex_date": days[10]}  # noqa: E731
        w = scanner_data.Identity(splits={"forward_splits": [row("TRUE", 4), row("FALSE", 4), row("TWICE", 4), row("TWICE", 2)]})
        self.assertEqual({k: v for k, v in w.check_splits(raw).items() if k != "unchecked"}["denied"], 1)
        self.assertEqual(scanner_data.eligible(raw, days, 16, w), ["TRUE"])

    def test_constant_volumes_have_no_correlation_and_an_empty_day_is_unknown(self):
        names = [f"S{i:03d}" for i in range(50)]
        bar = lambda v: {"o": 1.0, "h": 2.0, "l": 1.0, "c": 2.0, "v": v}  # noqa: E731
        day = lambda f: {k: {s: bar(f(i)) for i, s in enumerate(names)} for k in ("sip", "iex")}  # noqa: E731
        flat = day(lambda i: 100.0)
        c = scanner_data.compare(names, flat, [flat] * 14)
        self.assertIsNone(c["rank_corr"])
        json.dumps(c, allow_nan=False)
        empty = {"sip": {}, "iex": {}}
        c = scanner_data.compare(names, day(lambda i: 100.0 + i), [flat] * 7 + [empty] * 7)
        self.assertEqual(c["true_top20_rvol_median"], 1.4)                    # 139.5 / 100, not / 50
        hole = day(lambda i: 100.0)
        hole["sip"]["S000"]["v"] = None
        c = scanner_data.compare(names, hole, [flat] * 14)
        self.assertEqual((c["eligible"], c["unknown_volume"]), (49, 1))


if __name__ == "__main__":
    unittest.main()
