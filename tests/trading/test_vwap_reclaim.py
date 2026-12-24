"""Attacks on the VWAP Reclaim engine, written against trading/prereg/vwap-reclaim.draft.json."""
import copy
import dataclasses
import json
import math
import os
import tempfile
import unittest
from unittest import mock

import numpy as np

from trading import inplay as I
from trading import vwap_count as C
from trading import vwap_reclaim as V

FREE = lambda n, p: 0.0  # noqa: E731


def bars(rows, lag=2.0):
    """rows: (minute, open, high, low, close, volume[, vw])"""
    a = np.array([[r[0] * 60, *r[1:6], r[6] if len(r) > 6 else r[4]] for r in rows], float).reshape(-1, 7)
    return V.Bars(*a.T, a[:, 0] + 60 + lag)


def fell(volume=1000.0, to=97.0, m=30):
    """A first half hour from 100 down to ``to``."""
    p = np.linspace(100, to, m + 1)
    return [(i, p[i], max(p[i], p[i + 1]), min(p[i], p[i + 1]), p[i + 1], volume) for i in range(m)]


def flat(a, b, p=97.0, volume=1000.0):
    return [(i, p, p + .05, p - .05, p, volume) for i in range(a, b)]


def good(up=99.5, volume=2500.0, at=45):
    """Falls, stays low, then closes above the VWAP at minute ``at``."""
    return fell() + flat(30, at) + [(at, 97.0, up, 96.95, up, volume, up)]


def cand(b, past=None, dollars=1e8, sip=1e7):
    return V.Candidate([1000.0 * 10] * 20 if past is None else past, dollars, sip, b if isinstance(b, V.Bars) else bars(b))


TIGHT = lambda s, sent: (99.99, 100.0, .5)  # noqa: E731


class Selection(unittest.TestCase):
    def reasons(self, day, now=V.SELECT_AT):
        got, no = V.select(day, now)
        return got, {r["symbol"]: r["reason"] for r in no}

    def test_edges(self):
        day = {"FALL2": cand(fell(to=98.0)), "FALL199": cand(fell(to=98.01)), "UP": cand(fell(to=101)),
               "X199": cand(fell(), past=[15001.0] * 20), "X2": cand(fell(), past=[15000.0] * 20),
               "FEW": cand(fell(), past=[0.0] * 6 + [1.0] * 14), "OK15": cand(fell(), past=[0.0] * 5 + [1.0] * 15), "NONE": cand([])}
        got, no = self.reasons(day)
        self.assertEqual({s for s, _ in got}, {"FALL2", "X2", "OK15"})
        self.assertEqual(no, {"FALL199": "did_not_fall", "UP": "did_not_fall", "X199": "low_relative_volume", "FEW": "too_few_iex_sessions", "NONE": "no_data_at_selection"})

    def test_first_twenty_then_the_fall_without_replacement(self):
        day = {f"UP{i:02d}": cand(fell(to=103), past=[100.0 + i] * 20) for i in range(19)}
        day |= {"A": cand(fell(), past=[500.0] * 20), "B": cand(fell(), past=[600.0] * 20)}
        got, no = self.reasons(day)
        self.assertEqual(got, [("A", 19)])
        self.assertEqual(no["B"], "outside_top_20")

    def test_a_tie_goes_to_the_larger_dollar_volume_then_the_alphabet(self):
        day = {"B": cand(fell(), dollars=5), "A": cand(fell(), dollars=5), "Z": cand(fell(), dollars=9)}
        self.assertEqual([s for s, _ in V.select(day)[0]], ["Z", "A", "B"])

    def test_median_not_mean_and_incomplete_history_stops_the_run(self):
        spike = [10_000.0] * 19 + [1e9]
        self.assertEqual(len(V.select({"A": cand(fell(), past=spike)})[0]), 1)
        for past in ([1.0] * 19, [math.nan] * 20, [-1.0] * 20):
            with self.assertRaises(I.MissingData):
                V.select({"A": cand(fell(), past=past)})

    def test_a_bar_that_had_not_arrived_is_invisible(self):
        b = bars(fell(to=90.0))
        b.seen[-1] = V.SELECT_AT + .01                       # the last minute is late: the fall is read without it
        self.assertAlmostEqual(V.morning(b.known(V.SELECT_AT))[2], 100 - 10 * 29 / 30)


class Signals(unittest.TestCase):
    def test_the_plain_case(self):
        o = V.decide({"A": cand(good())}, 1e5, TIGHT)[0][0]
        self.assertEqual((o.sent, o.limit, o.stop, o.signal_close), (46 * 60 + 5, 99.69, 96.94, 99.5))
        self.assertEqual(o.qty, int(20 / (99.69 - 96.94)))    # 0.02% of 100,000 over the distance from the limit

    def test_every_condition_is_needed(self):
        ok = good()
        cases = {
            "volume_below_twice_the_median": good(volume=1999),
            "touches_but_does_not_close_above": ok[:-1] + [(45, 97, 99.5, 96.95, 97.0, 2500, 97.0)],
            "previous_close_not_below": ok[:-2] + [(44, 97, 100, 97, 99.9, 1000), (45, 99.9, 100, 99.5, 100, 2500, 100)],
            "gap_between_the_two_bars": ok[:-2] + ok[-1:],
            "too_early": fell()[:-1] + [(29, 97, 99.9, 97, 99.9, 9000, 99.9)],
            "too_late": fell() + flat(30, 120) + [(120, 97, 99.9, 96.9, 99.9, 9000, 99.9)],
        }
        for name, rows in cases.items():
            with self.subTest(name):
                self.assertIsNone(V.signal(bars(rows)))
        self.assertIsNotNone(V.signal(bars(good(volume=2000))))
        self.assertEqual(V.signal(bars(fell() + flat(30, 119) + [(119, 97, 99.9, 96.9, 99.9, 9000, 99.9)]))[0], 119)      # ends exactly at 11:30

    def test_a_missing_minute_counts_as_zero_volume_and_does_not_end_the_day(self):
        rows = [r for r in good() if r[0] not in (31, 33, 35)]
        self.assertIsNotNone(V.signal(bars(rows)))
        thin = [r for r in good() if r[0] < 25 or r[0] >= 44]        # of the 20 minutes before, one traded: the median is 0
        self.assertIsNone(V.signal(bars(thin)))

    def test_only_the_first_signal_counts_even_if_refused(self):
        tight = fell() + [(i, 98.4, 98.41, 98.39, 98.4, 1000) for i in range(30, 60)] + [(60, 98.4, 98.6, 98.4, 98.6, 9000, 98.6)]
        later = tight + [(i, 97, 97.1, 96.9, 97, 1000) for i in range(61, 70)] + [(70, 97, 99.9, 96.9, 99.9, 9000, 99.9)]
        got, no = V.decide({"A": cand(later)}, 1e5, TIGHT)
        self.assertEqual((got, no), ([], [{"symbol": "A", "reason": "stop_too_close"}]))

    def test_the_vwap_uses_only_bars_that_had_arrived(self):
        """Minute 20 traded a million shares at 96.5 and arrived twenty minutes late, after the signal: with
        it the VWAP of minute 44 lies lower and the closes before the signal are not under it."""
        rows = good()
        rows[20] = (20, 98.0, 98.1, 96.4, 96.5, 1e6, 96.5)
        b = bars(rows)
        b.seen[20] = 47 * 60
        without = bars(rows[:20] + rows[21:])
        self.assertEqual((V.signal(b)[0], V.signal(without)[0]), (45, 44))      # one row fewer: the same minute
        self.assertEqual(V.signal(b)[1], V.signal(without)[1])
        self.assertIsNone(V.signal(bars(rows)))

        def late(rows, k, at=47 * 60):                          # the same sessions with one bar late, or never there
            b = bars(rows)
            b.seen[k] = at
            return V.signal(b), V.signal(bars(rows[:k] + rows[k + 1:]))
        rng, seen = np.random.default_rng(1), 0
        for _ in range(200):
            rows = good()
            k = int(rng.integers(0, 44))
            m, o, h, lo, c, v = rows[k][:6]
            rows[k] = (m, o, h, lo, c, float(rng.lognormal(9, 3)))
            a, b_ = late(rows, k)
            self.assertEqual(a is None, b_ is None)
            if a:
                seen += 1
                self.assertEqual((rows[a[0]][0], a[1]), ((rows[:k] + rows[k + 1:])[b_[0]][0], b_[1]))
        self.assertGreater(seen, 100)

    def test_a_late_low_does_not_move_the_stop(self):
        rows = good()
        rows[43] = (43, 97, 97.05, 90.0, 97, 1000)
        b = bars(rows)
        self.assertEqual(V.signal(b)[1], 89.99)
        b.seen[43] = 47 * 60
        self.assertEqual(V.signal(b)[1], 96.94)

    def test_an_average_price_lies_inside_its_minute(self):
        for vw in (96.0, 98.0):
            with self.assertRaises(I.MissingData):
                bars([(3, 97, 97.5, 96.5, 97, 5, vw)])
        for vw in (96.5, 97.5, 96.49995):                       # the source rounds
            bars([(3, 97, 97.5, 96.5, 97, 5, vw)])

    def test_a_quote_of_unknown_or_old_age_is_no_quote(self):
        for age, ok in ((0.0, True), (I.MAX_QUOTE_AGE, True), (I.MAX_QUOTE_AGE + .01, False), (59.0, False), (-.1, False), (math.nan, False), (math.inf, False)):
            with self.subTest(age):
                got, no = V.decide({"A": cand(good())}, 1e5, lambda s, sent, age=age: (99.99, 100.0, age))
                self.assertEqual((len(got), [r["reason"] for r in no]), (1, []) if ok else (0, ["spread_too_wide_or_unknown"]))
        self.assertFalse(V.affordable((99.99, 100.0), 100.0, 90.0))      # a quote that does not say its age

    def test_a_late_bar_is_not_acted_on(self):
        b = bars(good())
        b.seen[-1] = b.t[-1] + 60 + V.SEND_AFTER + .01
        self.assertIsNone(V.signal(b))

    def test_the_future_never_changes_an_order(self):
        rng, orders = np.random.default_rng(0), 0
        for _ in range(300):
            n = 150
            step = np.r_[rng.normal(-.0012, .0015, 30), rng.normal(0, .003, n - 30)]
            c = 100 * np.exp(np.cumsum(step))
            o = np.r_[100, c[:-1]]
            v = rng.lognormal(7, .8, n)
            rows = [(i, o[i], max(o[i], c[i]) * 1.0005, min(o[i], c[i]) * .9995, c[i], v[i], (o[i] + c[i]) / 2) for i in range(n) if rng.random() < .93]
            day = {"A": cand(rows, past=[1.0] * 20)}
            full = V.decide(day, 1e5, TIGHT)[0]
            if not full:
                continue
            orders += 1
            cut = [r for r in rows if r[0] * 60 + 60 <= full[0].sent]
            junk = [(i, 1, 900, 1, 1, 1e9, 1) for i in range(int(cut[-1][0]) + 1, 160)]
            self.assertEqual(V.decide({"A": cand(cut + junk, past=[1.0] * 20)}, 1e5, TIGHT)[0], full)
        self.assertGreater(orders, 40)

    def test_bars_that_cannot_exist_stop_the_run(self):
        for row in ((3, 1, 1, 1, 1, 0), (3, 1, 1, 1, math.nan, 5), (3, 10, 9, 8, 9, 5), (3, -1, 1, -1, 1, 5)):
            with self.assertRaises(I.MissingData):
                bars([row])
        for rows in ([(3, 1, 1, 1, 1, 5)] * 2, [(4, 1, 1, 1, 1, 5), (3, 1, 1, 1, 1, 5)], [(3.5, 1, 1, 1, 1, 5)]):
            with self.assertRaises(ValueError):
                bars(rows)

    def test_sending_order_and_exposure(self):
        day = {f"S{i:02d}": cand(good(), past=[1000.0 + i] * 20) for i in range(20)}
        out, _ = V.decide(day, 1e9, TIGHT)
        self.assertEqual([o.symbol for o in out], sorted(day))                                        # same second: by rank
        self.assertLessEqual(sum(o.qty * o.limit for o in V.decide(day, 1e5, TIGHT)[0]), 1e5)


O = V.Reclaim("A", 3000.0, 100.20, 99.0, 100, 0, 100.0)


def tape(trades, quotes):
    t, q = np.array(trades, float).reshape(-1, 3), np.array([(x[0], x[1], x[2], *(x[3:] or (1e6, 1e6))) for x in quotes], float)
    return I.Tape(*t.T, *q.T)


def run(trades, quotes, **k):
    return V.simulate(O, tape(trades, quotes), FREE, **({"infer": False, "max_age": math.inf, "next_day": None} | k))


START = [(2990, 99.9, 100.0)]                                    # bought at 100.01 one second after sending


class Execution(unittest.TestCase):
    TARGET = 100.01 + 1.5 * 1.01

    def test_target(self):
        r = run([(1, 100, 1)], START + [(3100, self.TARGET, 102), (3200, self.TARGET + .02, 102)])
        self.assertEqual((r.reason, r.exit[0][0]), ("target", 3200))                                  # at the target, but below it after slippage
        self.assertGreaterEqual(r.exit[0][2], self.TARGET)
        self.assertAlmostEqual(r.r, 1.5, delta=.03)

    def test_a_trade_at_the_target_is_not_a_sale(self):
        r = run([(1, 100, 1), (3100, 110, 1)], START + [(4300, 100, 100.1)])
        self.assertEqual(r.reason, "time")

    def test_stop_and_its_reaction_time(self):
        r = run([(1, 100, 1), (3100, 99.0, 1)], START + [(3100, 98.9, 99.1), (3101, 98.0, 98.1), (3102, 97.0, 97.1)])
        self.assertEqual((r.reason, r.exit[0][0]), ("stop", 3101))
        self.assertAlmostEqual(r.exit[0][2], 98 * (1 - I.SLIP))
        self.assertLess(r.r, -1.9)                                                                    # never clipped at one risk

    def test_a_tie_is_the_stop(self):
        r = run([(1, 100, 1), (3100, 98.9, 1)], START + [(3100, 105, 105.1), (3100.5, 104, 104.1), (3102, 98, 98.1)])
        self.assertEqual(r.reason, "stop")
        self.assertGreaterEqual(r.exit[0][0], 3101)

    def test_twenty_minutes_from_the_first_fill(self):
        r = run([(1, 100, 1)], START + [(4200, 100.5, 100.6), (4201.0, 100.7, 100.8)])
        self.assertEqual((r.reason, r.exit[0][0]), ("time", 3001 + 1200))
        self.assertAlmostEqual(r.exit[0][2], 100.7 * (1 - I.SLIP))

    def test_entry_dies_after_thirty_seconds_and_respects_the_limit(self):
        self.assertEqual(run([(1, 100, 1)], [(2990, 100.2, 100.3), (3031, 99.9, 100)]).status, "not_filled")
        self.assertEqual(run([(1, 100, 1)], [(2990, 100.2, 100.3), (3030.9, 99.9, 100), (5000, 100, 100.1)]).status, "filled")
        self.assertEqual(run([(1, 100, 1)], [(2990, 100.1, 100.195)]).status, "not_filled")           # above the limit after slippage

    def test_part_at_the_target_the_rest_at_the_stop(self):
        up = self.TARGET + .1
        r = run([(1, 100, 1), (3300, 98.9, 1)], START + [(3100, up, up + .1, 400, 1), (3110, 100, 100.1), (3300, 98.9, 99), (3301, 98.5, 98.6)], share=.10)
        self.assertEqual([(t, n) for t, n, *_ in r.exit], [(3100, 40), (3301, 60)])
        self.assertEqual(r.reason, "stop")

    def test_no_stop_or_target_in_the_first_two_seconds(self):
        up = self.TARGET + 1
        r = run([(1, 100, 1), (3002, 90, 1), (3002.5, 100, 1)], START + [(3001.5, up, up + .1), (3002.9, 100, 100.1), (4201, 100, 100.1)])
        self.assertEqual(r.reason, "time")

    def test_missing_evidence_stops_the_run(self):
        k = tape([(1, 100, 1)], START + [(4300, 100, 100.1)])
        with self.assertRaises(I.MissingData):
            V.simulate(O, k, None)
        with self.assertRaises(I.MissingData):
            V.simulate(O, tape([], START), FREE)
        with self.assertRaises(I.MissingData):
            run([(1, 100, 1)], [(3000, 99.9, 100.0), (23000, 100, 100.1, 0, 0)], share=.10, max_age=5)             # nothing to sell to, and no next session

    def test_books_balance_and_unpredictable_prices_earn_nothing_before_costs(self):
        rng, x, why = np.random.default_rng(5), [], set()
        for _ in range(4000):
            t = np.sort(rng.uniform(2900, 5200, 500))
            p = 100 + np.cumsum(rng.normal(0, .06, 500))
            p += 100.05 - p[np.searchsorted(t, 3001) - 1]
            sz = rng.integers(1, 30, (2, 500)) * 100.0
            k = I.Tape(t, p, np.ones(500), t, p - .01, p + .01, *sz)
            r = V.simulate(O, k, FREE, close=6000, infer=False, max_age=30, next_day=I.Tape(*(np.array([v]) for v in (0., 100., 1., 0., p[-1] - .01, p[-1] + .01, 1e9, 1e9))))
            if r.qty:
                self.assertEqual(sum(n for _, n, *_ in r.exit), r.qty)
                why.add(r.reason)
                x.append((r.pnl + r.stress) / r.planned_value)
        self.assertGreater(len(x), 2500)
        self.assertGreaterEqual(why, {"stop", "target", "time"})
        self.assertLess(abs(np.mean(x) / (np.std(x) / math.sqrt(len(x)))), 3.5)


class Registration(unittest.TestCase):
    def test_numbers_match_the_draft(self):
        with open(os.path.join(os.path.dirname(V.__file__), "prereg", "vwap-reclaim.draft.json"), encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual(d["constants"], {k: getattr(V, k) for k in d["constants"]})
        named = {k for k in vars(V) if k.isupper() and len(k) > 1}
        self.assertEqual(set(d["constants"]), named)


class Count(unittest.TestCase):
    def test_a_bar_that_cannot_exist_is_counted_and_never_used(self):
        from tests.trading import test_reviewer_vwap as T
        whole = C.minute_bars

        def broken(day, rows):
            return whole(day, [{**r, "vw": r["h"] + 1} for r in rows])
        with mock.patch.object(C, "minute_bars", broken):
            r = C.run(T.market(after=90.0), T.broker, T.DAYS[0], T.DAYS[-1], log=lambda *a, **k: None, busy=lambda: False)
        self.assertEqual((r["signals"], r["by_year"]["2024"]["impossible_bars"]), ([], 1))
        self.assertIn("cannot exist: 1", C.summary(r))

    def test_a_year_that_was_saved_survives_a_write_that_dies(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "count.json")
            C.save(p, {"years": [2020]})
            with self.assertRaises(TypeError):
                C.save(p, {"years": [2020, object()]})
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"years": [2020]})


class Spread(unittest.TestCase):
    def test_the_rule_is_asked_at_the_sending_and_unknown_refuses(self):
        asked = []
        for q, n in (((99.99, 100.0, 1), 1), (None, 0), ((99.99, 0.0, 1), 0), ((0.0, 100.0, 1), 0), ((100.0, 99.99, 1), 0), ((50.0, 100.0, 1), 0)):
            got, no = V.decide({"A": cand(good())}, 1e5, lambda s, sent, q=q: (asked.append((s, sent)), q)[1])
            self.assertEqual((len(got), sum(x["reason"] == "spread_too_wide_or_unknown" for x in no)), (n, 1 - n))
        self.assertEqual(asked, [("A", V.decide({"A": cand(good())}, 1e5, TIGHT)[0][0].sent)] * 6)


if __name__ == "__main__":
    unittest.main()
