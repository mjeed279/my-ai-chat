import copy
import math
import unittest

import numpy as np

from trading import inplay as I

A = lambda *v: np.array(v, float)  # noqa: E731


def tape(trades, quotes, **k):
    t, q = np.array(trades, float).reshape(-1, 3), np.array(quotes, float).reshape(-1, 5)
    return I.Tape(*t.T, *q.T, **k)


def quote(t, bid, ask, size=10_000):
    return (t, bid, ask, size, size)


FREE = lambda n, p: 0.0  # noqa: E731


def sim(o, k, halts=(), fee=FREE, **kw):
    kw = {"share": .5, "react": .25, "infer": False, "max_age": math.inf} | kw      # the hand-worked numbers below use these
    return I.simulate(o, k, fee, halts, **kw)


def morning(bid):
    """A next session whose book opens at ``bid`` and is deep."""
    return tape([(0, bid, 1)], [(0, bid, bid + .1, 1e9, 1e9)])


ORDER = I.Order("X", 302, 100.0, 100.20, 2.0, 100, (0,) * 5)       # stop distance 0.20


def world(seed=0, n=40, delay=0.0):
    rng, out = np.random.default_rng(seed), {}
    for i in range(n):
        t = np.sort(rng.uniform(0, 900, 300))
        p = np.round(50 * np.exp(np.cumsum(rng.normal(0, 4e-4, 300))), 2)
        q = np.sort(rng.uniform(0, 900, 200))
        b = p[np.maximum(np.searchsorted(t, q) - 1, 0)]
        lag = rng.exponential(delay, 300) if delay else 0.0
        out[f"S{i:02d}"] = I.Stock(1.5, 8_000, 1e6, I.Tape(t, p, rng.integers(1, 200, 300).astype(float), q, b - .01, b + .01,
                                                        np.full(200, 500.), np.full(200, 500.), t + lag, q + delay))
    return out


class Decision(unittest.TestCase):
    def test_prefix_invariance(self):
        for delay, sent in ((0.0, 302.0), (3.0, 302.0), (3.0, 330.0)):
            for seed in range(5):
                day = world(seed, delay=delay)
                full = I.decide(day, sent, 1e5)
                self.assertTrue(full[0])
                cut = {s: I.Stock(k.atr, k.open_volume, k.sip_open_volume, k.tape.known(sent)) for s, k in day.items()}
                self.assertEqual(repr(I.decide(cut, sent, 1e5)), repr(full))

    def test_scrambling_what_had_not_arrived_changes_nothing(self):
        day, rng = world(3, delay=3.0), np.random.default_rng(9)
        full = I.decide(day, 302, 1e5)
        other = copy.deepcopy(day)
        self.assertTrue(any(((k.tape.seen > 302) & (k.tape.t < 300)).any() for k in day.values()))   # inside the window but late
        for k in other.values():
            m, q = k.tape.seen > 302, k.tape.qseen > 302
            k.tape.p[m] = rng.uniform(1, 500, m.sum())
            k.tape.s[m] = 1e9
            k.tape.ask[q] = 900
        self.assertEqual(repr(I.decide(other, 302, 1e5)), repr(full))

    def test_the_check_can_fail(self):
        day = world(3)
        day2 = copy.deepcopy(day)
        for k in day2.values():
            k.tape.s[k.tape.t < 100] *= 9
        self.assertNotEqual(repr(I.decide(day, 302, 1e5)), repr(I.decide(day2, 302, 1e5)))

    def test_top_twenty_first_then_direction(self):
        day = {}
        for i in range(30):
            up = i % 2 == 0
            day[f"S{i:02d}"] = I.Stock(1, 100, 1e6, tape([(1, 50, 1000 - i), (200, 51 if up else 49, 100)], [quote(250, 49.9, 50.1)]))
        o, no = I.decide(day, 302, 1e5)
        self.assertEqual([x.symbol for x in o], [f"S{i:02d}" for i in range(0, 20, 2)])
        self.assertEqual(len(o) + len(no), 30)
        self.assertEqual(sum(r["reason"] == "outside_top_20" for r in no), 10)

    def test_features_levels_and_size(self):
        day = {"X": I.Stock(2, 100, 5_000, tape([(0, 50, 100), (100, 51, 100), (170, 50.5, 100), (290, 52, 200)], [quote(100, 1, 9), quote(250, 51.95, 52.05)]))}
        o = I.decide(day, 302, 1e5)[0][0]
        self.assertEqual((o.trigger, o.limit), (52.01, 52.21))
        np.testing.assert_allclose(o.x, (5, (100 - 100 + 200) / 500, 1, ((52 - 50.5) - (51 - 50)) / 2, .1 / .2))
        self.assertEqual(o.qty, 50)                                 # 1% of the earlier sessions' opening volume binds

    def test_size_never_uses_the_days_sip_volume(self):
        self.assertEqual(set(I.Stock.__annotations__), {"atr", "open_volume", "sip_open_volume", "tape", "bar"})
        day = world(1)
        self.assertLessEqual(sum(o.qty * o.limit for o in I.decide(day, 302, 1e5)[0]), 1e5)

    def test_ranking_on_the_bar(self):
        k = tape([(1, 50, 10), (200, 51, 10)], [quote(250, 49.9, 50.1)])
        day = {"A": I.Stock(1, 100, 1e6, k, (500, 303)), "B": I.Stock(1, 100, 1e6, k, (900, 303)), "LATE": I.Stock(1, 100, 1e6, k, (9e9, 305.1)),
               "LOW": I.Stock(1, 100, 1e6, k, (99, 303)), "NOBAR": I.Stock(1, 100, 1e6, k, (0, 303))}
        o, no = I.decide(day, 305, 1e5)
        self.assertEqual([(x.symbol, x.x[0]) for x in o], [("B", 9), ("A", 5)])
        self.assertEqual({r["symbol"]: r["reason"] for r in no}, {"LATE": "no_data_at_decision", "NOBAR": "no_data_at_decision", "LOW": "low_relative_volume"})
        rest = {f"S{i:02d}": I.Stock(1, 100, 1e6, k if i < 20 else None, (1000 - i, 303)) for i in range(40)}
        self.assertEqual(len(I.decide(rest, 305, 1e5)[0]), 20)              # nobody outside the twenty needs a tape
        rest["S05"].tape = None
        with self.assertRaises(I.MissingData):
            I.decide(rest, 305, 1e5)
        for bad in (math.nan, -5.0):
            with self.assertRaises(I.MissingData):
                I.shortlist({"A": I.Stock(1, 100, 1e6, k, (bad, 303))}, 305)

    def test_no_decision_before_the_range_is_complete(self):
        with self.assertRaises(ValueError):
            I.decide(world(), 299, 1e5)

    def test_a_time_that_is_not_one_decides_nothing(self):
        for bad in (math.nan, math.inf, -5.0, 0.0):
            with self.assertRaises(ValueError):
                I.decide(world(), bad, 1e5)
            with self.assertRaises(ValueError):
                I.shortlist(world(), bad)
            with self.assertRaises(I.MissingData):
                I.Order("X", bad, 100.0, 100.2, 2.0, 100, ())
            with self.assertRaises(I.MissingData):
                I.shortlist({"A": I.Stock(1, 100, 1e6, None, (500, bad))}, 305)
        for o in ((302, 100.0, 99.9, 2.0, 100), (302, 100.0, math.nan, 2.0, 100), (302, 100.0, 100.2, 0.0, 100), (302, 100.0, 100.2, 2.0, 0)):
            with self.assertRaises(I.MissingData):
                I.Order("X", *o, ())

    def test_the_size_covers_every_share_bought_at_the_limit(self):
        for seed in range(5):
            for o in I.decide(world(seed), 302, 1e5)[0]:
                self.assertLessEqual(o.qty * (o.limit - (o.trigger - I.STOP_ATR * o.atr)), I.RISK * 1e5 + 1e-6)
                self.assertAlmostEqual(o.risk, o.qty * (o.limit - o.trigger + I.STOP_ATR * o.atr))

    def test_row_seen_before_it_happened(self):
        with self.assertRaises(ValueError):
            tape([(5, 1, 1)], [], seen=A(4))


class Execution(unittest.TestCase):
    def test_touch_is_not_a_fill(self):
        r = sim(ORDER, tape([(310, 100, 1)], [quote(300, 100.3, 100.4)]))
        self.assertEqual((r.status, r.pnl), ("not_filled", 0))
        self.assertEqual(sim(ORDER, tape([(310, 99.99, 1)], [quote(300, 99, 100)])).status, "not_triggered")

    def test_never_above_the_limit_even_after_slippage(self):
        q = [quote(300, 100.1, 100.195), quote(400, 100.05, 100.15), quote(23200, 101, 101.1)]
        r = sim(ORDER, tape([(310, 100, 1)], q))
        self.assertEqual(r.entry[0][0], 400)                        # 100.195 plus 1 bp is above 100.20
        self.assertLessEqual(max(p for _, _, p, _ in r.entry), ORDER.limit)

    def test_partial_fill_and_repeated_quote(self):
        q = [quote(300, 99.9, 100, 40), quote(320, 99.9, 100, 40), quote(330, 99.9, 100, 60), quote(340, 100.5, 100.6), quote(23150, 101, 101.1)]
        r = sim(ORDER, tape([(310, 100, 1)], q))
        self.assertEqual([n for _, n, _, _ in r.entry], [20, 10])   # half of 40, nothing on a repeat, half of the added 20
        self.assertEqual((r.status, r.qty), ("partial", 30))

    def test_loss_before_the_stop_exists(self):
        q = [quote(300, 99.99, 100), quote(311, 97, 97.1), quote(320, 96, 96.1)]
        r = sim(ORDER, tape([(310, 100, 1), (311, 97, 1)], q))
        self.assertEqual(r.reason, "stop")
        self.assertAlmostEqual(r.unprotected, 100 * (97 - 100.01), places=6)
        self.assertGreaterEqual(r.exit[0][0], r.entry[0][0] + I.PROTECT)
        self.assertLess(r.r, -10)                                   # planned risk 1 R, real loss far larger

    def test_no_stop_exists_in_the_first_two_seconds(self):
        q = [quote(300, 99.99, 100), quote(311, 97, 97.1), quote(311.5, 100.5, 100.6), quote(23100, 101, 101.1)]
        r = sim(ORDER, tape([(310, 100, 1), (311, 97, 1), (311.5, 100.5, 1)], q))
        self.assertEqual(r.reason, "close")                         # a dip that recovered could not have triggered it
        self.assertLess(r.unprotected, -300)

    def test_parts_at_different_prices_stay_inside_the_planned_risk(self):
        """ORDER may lose 100 x (0.20 + 0.20) = 40. It first buys 40 at 99.60, under the trigger, so the stop is
        99.39; at the limit each further share risks 0.81. The old figure was 100 x 0.20 whatever was paid."""
        q = [quote(300, 99.5, 99.6, 80), quote(330, 100.1, 100.18, 1e4), quote(23150, 101, 101.1)]
        r = sim(ORDER, tape([(310, 100, 1)], q))
        first, stop = 99.6 * (1 + I.SLIP), 99.6 * (1 + I.SLIP) - .2
        rest = int((40 - 40 * .2) / (100.2 - stop))
        self.assertEqual([n for _, n, *_ in r.entry], [40, rest])
        self.assertAlmostEqual(r.planned_risk, 40 * .2 + rest * (100.18 * (1 + I.SLIP) - stop))
        self.assertLessEqual(r.planned_risk, ORDER.risk)
        self.assertAlmostEqual(first - stop, .2)
        rng = np.random.default_rng(12)
        for _ in range(300):                                    # whatever is paid, first or last
            t = np.sort(rng.uniform(302, 23400, 200))
            p = 100 + np.cumsum(rng.normal(0, .08, 200))
            r = sim(ORDER, I.Tape(t, p, np.ones(200), t, p - .01, p + .01, np.full(200, 1e6), rng.integers(1, 90, 200).astype(float)))
            self.assertLessEqual(r.planned_risk, ORDER.risk + 1e-9)

    def test_a_stock_that_opens_late_was_not_tradable_before(self):
        t = np.arange(900.0, 23400.0, 60.0)                     # its first trade is at 09:45; quotes are shown from the bell on
        q = np.arange(0.0, 23400.0, 2.0)
        k = I.Tape(t, np.full(len(t), 100.0), np.ones(len(t)), q, np.full(len(q), 99.9), np.full(len(q), 100.0), np.full(len(q), 1e6), np.full(len(q), 1e6))
        self.assertEqual(I.infer_halts(k.t)[0], (0.0, 900.0))
        self.assertEqual(I.take(1, 305.0, 23000.0, 10, k, I.infer_halts(k.t))[0][0], 900.0)

    def test_the_next_session_may_close_early(self):
        k, h = tape([(310, 100, 1), (400, 99, 1)], [quote(300, 99.99, 100), quote(400, 99, 99.1)]), [(400, 23400)]
        late = tape([(0, 60, 1)], [quote(13000, 60, 60.1)])     # after the bell of a session that ended at 13:00
        self.assertEqual(sim(ORDER, k, h, next_day=late).reason, "forced_overnight")
        with self.assertRaises(I.MissingData):
            sim(ORDER, k, h, next_day=late, next_close=12600.0)
        self.assertEqual(sim(ORDER, k, h, next_day=I.WORTHLESS).reason, "worthless")

    def test_halt_blocks_and_gap_fills_after_it(self):
        q = [quote(300, 99.99, 100), quote(400, 99.7, 99.8), quote(1000, 90, 90.1)]
        r = sim(ORDER, tape([(310, 100, 1), (400, 99.7, 1)], q), halts=[(400, 1000)])
        self.assertEqual(r.exit[0][0], 1000)
        self.assertAlmostEqual(r.exit[0][2], 90 * (1 - I.SLIP))

    def test_quote_from_before_a_halt_is_never_used(self):
        q = [quote(300, 99.99, 100), quote(390, 99.7, 99.8), quote(1005, 90, 90.1)]
        r = sim(ORDER, tape([(310, 100, 1), (1000, 90, 1)], q), halts=[(400, 1000)])
        self.assertEqual(r.exit[0][0], 1005)

    def test_halt_to_the_close_needs_the_next_open(self):
        k, h = tape([(310, 100, 1), (400, 99, 1)], [quote(300, 99.99, 100), quote(400, 99, 99.1)]), [(400, 23400)]
        with self.assertRaises(ValueError):
            sim(ORDER, k, h)
        r = sim(ORDER, k, h, next_day=morning(50))
        self.assertEqual(r.reason, "forced_overnight")
        self.assertLess(r.pnl, -4900)

    def test_exit_eats_through_thin_quotes(self):
        q = [quote(300, 99.99, 100), quote(400, 99.7, 99.8, 100), quote(401, 99.5, 99.6, 100)]
        r = sim(ORDER, tape([(310, 100, 1), (400, 99.7, 1)], q))
        self.assertEqual([n for _, n, _, _ in r.exit], [50, 50])
        self.assertLess(r.exit[1][2], r.exit[0][2])

    def test_costs_once_and_stress_keeps_the_fills(self):
        q = [quote(300, 99.98, 100), quote(23100, 101, 101.04)]
        r = sim(ORDER, tape([(310, 100, 1)], q), fee=lambda n, p: 1.0)
        self.assertAlmostEqual(r.pnl, 100 * (101 * .9999 - 100 * 1.0001) - 1, places=6)
        self.assertAlmostEqual(r.stress, 100 * (.01 + .02) + 100 * 1e-4 * (100 * 1.0001 + 101 * .9999) + 1, places=6)

    def test_cancel_and_early_close(self):
        k = tape([(12000, 100, 1)], [quote(300, 99.9, 100)])
        self.assertEqual(sim(ORDER, k, close=12600).status, "not_triggered")
        self.assertEqual(sim(ORDER, k, close=23400).status, "filled")

    def test_shares_always_balance(self):
        rng = np.random.default_rng(0)
        seen = set()
        for _ in range(300):
            t = np.sort(rng.uniform(300, 23400, 400))
            p = 100 + np.cumsum(rng.normal(0, .05, 400))
            sz = rng.integers(1, 200, 400).astype(float)
            k = I.Tape(t, p, sz, t, p - .01, p + .01, sz, sz)
            r = sim(ORDER, k, I.infer_halts(t), next_day=morning(95))
            seen.add(r.status)
            self.assertEqual(sum(n for _, n, _, _ in r.exit), r.qty)
            self.assertLessEqual(r.qty, ORDER.qty)
            self.assertTrue(all(x[2] <= ORDER.limit for x in r.entry))
        self.assertGreaterEqual(len(seen), 2)

    def test_infer_halts(self):
        self.assertEqual(I.infer_halts(A(0, 100, 500, 23300)), [(100, 500), (500, 23300)])


class Models(unittest.TestCase):
    def setUp(self):
        r = np.random.default_rng(0)
        self.x = r.normal(size=(3000, 5))
        self.y = 30 * self.x[:, 0] + r.normal(0, 30, 3000)

    def test_learns_and_never_looks_at_the_judged_data(self):
        a = I.scores(self.x[:2000], self.y[:2000], self.x[2000:])
        for k in ("relative_volume", "ridge", "logistic"):
            self.assertGreater(np.corrcoef(a[k][0], self.y[2000:])[0, 1], .5)
            self.assertAlmostEqual(a[k][1].mean(), .2, delta=.04)
        b = I.scores(self.x[:2000], self.y[:2000], np.r_[self.x[2000:2500], self.x[2500:] * 50])
        for k in a:
            np.testing.assert_array_equal(a[k][0][:500], b[k][0][:500])
            np.testing.assert_array_equal(a[k][1][:500], b[k][1][:500])

    def test_missing_value_takes_the_training_median(self):
        x = self.x[:5].copy()
        x[0, 4] = np.nan
        s = I.scores(self.x, self.y, x)
        self.assertTrue(all(np.isfinite(v[0]).all() for v in s.values()))
        self.assertAlmostEqual(s["spread_cost"][0][0], -np.median(self.x[:, 4]))


    def test_a_model_that_did_not_settle_is_refused(self):
        x = self.x[:500]
        I.Model("logistic", x, self.y[:500])
        with self.assertRaisesRegex(I.MissingData, "converge"):  # every trade is in the top fifth: the intercept runs away
            I.Model("logistic", x, np.ones(500))


class Statistics(unittest.TestCase):
    def test_shuffling_inside_sessions_averages_zero(self):
        r = np.random.default_rng(1)
        day = np.sort(r.integers(0, 60, 400))
        lift = r.normal(size=60)[day]
        s, y = lift + r.normal(size=400), lift + r.normal(size=400)
        shuffled = [I.within(s[np.lexsort((r.random(400), day))], y, day, 60)[0] for _ in range(2000)]
        self.assertAlmostEqual(np.mean(shuffled), 0, delta=.005)
        obs, _, info = I.within(s, y, day, 60)
        self.assertGreater(info["spearman_over_all"], .25)          # good sessions alone look like skill
        self.assertLess(abs(obs), .15)

    def test_against_a_plain_calculation(self):
        r = np.random.default_rng(4)
        day, s, y = r.integers(0, 9, 50), r.integers(0, 6, 50).astype(float), r.normal(size=50)
        mid = lambda v: np.array([np.sum(v < x) + (np.sum(v == x) - 1) / 2 for x in v])  # noqa: E731
        a, b = mid(s), mid(y)
        for d in range(9):
            a[day == d] -= a[day == d].mean()
            b[day == d] -= b[day == d].mean()
        self.assertAlmostEqual(I.within(s, y, day, 9)[0], np.corrcoef(a, b)[0, 1])

    def test_it_is_not_shrunk_by_few_trades_a_session(self):
        r = np.random.default_rng(5)
        for n in (2, 3, 10):
            day = np.repeat(np.arange(20_000 // n), n)
            z = r.normal(size=len(day))
            self.assertAlmostEqual(I.within(.1 * z + math.sqrt(.99) * r.normal(size=len(day)), z, day, day[-1] + 1)[0], .0955, delta=.025)

    def test_ties_and_single_trade_sessions(self):
        self.assertEqual(I.within(np.ones(10), np.arange(10.), np.repeat([0, 1], 5), 2)[0], 0)
        self.assertEqual(I.within(np.arange(10.), np.arange(10.), np.arange(10), 10)[0], 0)

    def test_real_skill_is_found(self):
        r, W = np.random.default_rng(2), I.draws(300, 500)
        day = np.repeat(np.arange(300), 6)
        s = r.normal(size=1800)
        y = 10 * s + r.normal(0, 30, 1800)
        self.assertLess(I.rank_test(s, s > .84, y, day, 300, W)["p"], .01)
        self.assertGreater(I.rank_test(-s, -s > .84, y, day, 300, W)["p"], .9)

    def test_nothing_chosen_never_passes(self):
        W = I.draws(50, 200)
        day = np.repeat(np.arange(50), 4)
        y = np.random.default_rng(0).normal(size=200)
        self.assertEqual(I.rank_test(y, np.zeros(200, bool), y, day, 50, W)["p"], 1)

    def test_holm(self):
        h = I.holm({"a": .01, "b": .04, "c": .03})
        self.assertEqual([round(h[k]["adjusted"], 3) for k in "abc"], [.03, .06, .06])
        self.assertEqual([h[k]["reject"] for k in "abc"], [True, False, False])

    def test_concentration(self):
        d = I.without(np.array(list("abcdefg")), ["X", "Y", "X"], A(9, 1, 1, 1, 1, 1, -2), A(10, 3, -1))
        self.assertEqual((d["total"], d["without_best_sessions"], d["best_stock"], d["without_best_stock"]), (12, -1, "X", 3))


class DataChecks(unittest.TestCase):
    def test_delay(self):
        rows = [("d1", "A", 900), ("d1", "B", 930), ("d2", "A", 960), ("d2", "B", 945), ("d3", "A", None), ("d3", "B", None)]
        r = I.delay_report(rows, 15)
        self.assertEqual((r["all"]["n"], r["sessions"], r["missing"], r["stress_delay_s"]), (4, 3, [("d3", "A"), ("d3", "B")], 975))      # d3 was an outage
        self.assertEqual(r["by_symbol"]["A"]["n"], 2)

    def test_a_delay_is_measured_on_every_symbol_or_not_at_all(self):
        """The one nobody waited for is the slow one: statistics of the others would look better."""
        rows = [("d1", "A", 900), ("d1", "B", 930), ("d2", "A", 960), ("d2", "B", 945)]
        for bad in ([*rows[:3], ("d2", "B", None)], rows[:3], [*rows, rows[0]], *([*rows[:3], ("d2", "B", x)] for x in (-1, math.nan, math.inf, True, "900"))):
            with self.subTest(bad[-1]), self.assertRaises(I.MissingData):
                I.delay_report(bad, 15)
        with self.assertRaises(I.MissingData):
            I.delay_report(rows, math.nan)

    def test_roster_and_coverage(self):
        t = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n20240102|AAA|1|0|900000|B,Q,N\n20240102|DEAD|1|0|800000.5|Q\n20240102|TINY|1|0|5|Q\n3"
        day = I.finra_symbols(t)
        self.assertEqual(set(day), {"AAA", "DEAD", "TINY"})
        c = I.coverage({"d": day}, {"d": {"AAA"}})
        self.assertEqual((c["coverage"], c["missing"], c["ok"]), (.5, {"DEAD": 1}, False))
        self.assertTrue(I.coverage({"d": day}, {"d": {"AAA", "DEAD"}})["ok"])
        self.assertFalse(I.coverage({}, {})["ok"])


if __name__ == "__main__":
    unittest.main()
