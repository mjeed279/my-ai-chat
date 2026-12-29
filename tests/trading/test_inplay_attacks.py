"""Attacks on the stocks-in-play engine, one class per requirement of ChatGPT's round 8.
They are written against the rules of the registration, not against the code."""
import inspect
import json
import math
import os
import unittest

import numpy as np

from trading import inplay as I
from trading import inplay_rehearsal as R

FEE = R.FEES.on(R.DAY)
ORDER = I.Order("X", 302, 100.0, 100.20, 2.0, 100, (0,) * 5)


def tape(trades, quotes):
    t, q = np.array(trades, float).reshape(-1, 3), np.array(quotes, float).reshape(-1, 5)
    return I.Tape(*t.T, *q.T)


def morning(bid):
    return tape([(0, bid, 1)], [(0, bid, bid + .1, 1e9, 1e9)])


def S(*a, **k):
    """Tapes of a few rows: no silence of theirs is a halt and no quote of theirs is old."""
    return I.simulate(*a, **({"infer": False, "max_age": math.inf} | k))


def random_case(rng, n=500):
    t = np.sort(np.r_[rng.uniform(300, 1200, n // 2), rng.uniform(1200, 23400, n - n // 2)])
    p = 99.9 + np.cumsum(rng.normal(0, .04, n))
    if rng.random() < .3:                                       # a jump straight past the limit
        p += np.where(t > rng.uniform(302, 3000), 3 + max(0, 100 - p.max()), 0)
    half = rng.uniform(.005, .05, n)
    halts = []
    if rng.random() < .5:
        a = rng.uniform(310, 20000)
        halts = [(a, a + rng.uniform(300, 4000))]
        keep = np.array([not (halts[0][0] <= u < halts[0][1]) for u in t])
        t, p, half = t[keep], p[keep], half[keep]
    sz = rng.integers(0, 6, (2, len(t))) * 100.0
    return I.Tape(t, p, np.ones(len(t)), t, np.round(p - half, 2), np.round(p + half, 2) + .01, *sz), halts


class Liquidity(unittest.TestCase):
    def test_flickering_price_is_not_endless_liquidity(self):
        q = [(300 + i / 10, 99.9, 100.0 + .01 * (i % 2), 100, 100) for i in range(200)] + [(23150, 101, 101.1, 1e6, 1e6)]
        r = S(ORDER, tape([(301, 100, 1)], q), FEE, share=.10, react=.25)
        self.assertEqual(r.qty, 20)                                 # 10 at each of the two prices, once

    def test_rules_hold_for_every_share_and_reaction(self):
        rng, seen = np.random.default_rng(0), set()
        for _ in range(60):
            k, halts = random_case(rng)
            for share in (.05, .10, .25, .50):
                for react in (.25, 1, 5, 10):
                    r = S(ORDER, k, FEE, halts, next_day=morning(97), share=share, react=react)
                    seen.add(r.status)
                    self.assertEqual(sum(x[1] for x in r.exit), r.qty)
                    self.assertLessEqual(r.qty, ORDER.qty)
                    for side, fills in ((1, r.entry), (-1, [x for x in r.exit if x[0] < I.CLOSE])):
                        px, sz = (k.ask, k.as_) if side > 0 else (k.bid, k.bs)
                        for t, n, p, _ in fills:
                            i = int(np.searchsorted(k.qt, t, "right")) - 1
                            self.assertAlmostEqual(p, px[i] * (1 + side * I.SLIP))
                            self.assertFalse(any(a <= t < b for a, b in halts))
                            same = [m for u, m, v, _ in fills if v == p and t - I.REFILL < u <= t]
                            self.assertLessEqual(sum(same), share * sz[i] + 1e-9)
                            if side > 0:
                                self.assertLessEqual(p, ORDER.limit)
                    if r.entry:
                        hit = k.t[(k.t > ORDER.sent) & (k.p >= ORDER.trigger)]
                        early = k.p[k.t <= ORDER.sent]
                        first = ORDER.sent if len(early) and early[-1] >= ORDER.trigger else hit[0]
                        self.assertGreaterEqual(r.entry[0][0], first + react - 1e-9)
                        for t, *_ in r.exit:                    # no share leaves before its own stop exists
                            self.assertLessEqual(sum(n for u, n, *_ in r.exit if u <= t), sum(n for u, n, *_ in r.entry if u + I.PROTECT <= t + 1e-9))
        self.assertEqual(seen, {"filled", "partial", "not_filled", "not_triggered"})

    def test_smaller_share_never_buys_more(self):
        rng = np.random.default_rng(1)
        for _ in range(100):
            k, halts = random_case(rng)
            buys = [sum(x[1] for x in I.take(1, 302, 21600, 100, k, halts, 100.2, s, max_age=math.inf)) for s in (.05, .10, .25, .50)]
            self.assertEqual(buys, sorted(buys))

    def test_stop_sale_waits_for_the_reaction_time(self):
        k = tape([(310, 100, 1), (400, 99, 1)], [(300, 99.99, 100, 1e6, 1e6), (400, 99, 99.1, 1e6, 1e6), (404, 98, 98.1, 1e6, 1e6)])
        for react, t, bid in ((.25, 400.25, 99), (5, 405, 98)):
            x = S(ORDER, k, FEE, react=react).exit[0]
            self.assertAlmostEqual(x[0], t)
            self.assertAlmostEqual(x[2], bid * (1 - I.SLIP))

    def test_no_share_above_the_whole_quote(self):
        for s in (0, -1, 1.01):
            with self.assertRaises(ValueError):
                I.take(1, 0, 1, 1, tape([], []), share=s)


class Causality(unittest.TestCase):
    def test_the_future_does_not_change_past_fills(self):
        rng, checked = np.random.default_rng(2), 0
        for _ in range(150):
            k, _ = random_case(rng)
            a = S(ORDER, k, FEE, next_day=morning(97))
            if not a.entry:
                continue
            cut = a.entry[-1][0] + rng.uniform(0, 3000)
            other = I.Tape(k.t, np.where(k.t > cut, 150.0, k.p), k.s, k.qt, np.where(k.qt > cut, 149.0, k.bid), np.where(k.qt > cut, 151.0, k.ask), k.bs, k.as_)
            b = S(ORDER, other, FEE, next_day=morning(97))
            self.assertEqual([x for x in a.entry if x[0] <= cut], [x for x in b.entry if x[0] <= cut])
            self.assertEqual([x for x in a.exit if x[0] <= cut], [x for x in b.exit if x[0] <= cut])
            checked += 1
        self.assertGreater(checked, 50)

    def test_outcome_is_measured_on_the_ordered_value(self):
        k = tape([(310, 100, 1)], [(300, 99.98, 100, 100, 100), (320, 109, 110, 1e6, 1e6), (23100, 110, 110.1, 1e6, 1e6)])
        r = S(ORDER, k, FEE)                               # ran away after 10 of 100 shares
        self.assertEqual((r.status, r.qty), ("partial", 10))
        self.assertAlmostEqual(r.bps, r.pnl / (100 * 100.20) * 1e4)

    def test_partial_fills_do_not_invent_profit(self):
        rng, x, filled = np.random.default_rng(8), [], []
        for _ in range(6000):
            n = 150
            t = np.sort(rng.uniform(302, 23400, n))
            p = 100 + np.cumsum(rng.normal(0, .1, n))
            k = I.Tape(t, p, np.ones(n), t, p - .01, p + .01, np.full(n, 1e6), np.full(n, 200.))
            r = S(ORDER, k, FEE)
            if r.qty:
                x.append((r.pnl + r.stress) / r.planned_value)
                filled.append((r.pnl + r.stress) / r.value)
        z = lambda v: np.mean(v) / (np.std(v) / math.sqrt(len(v)))  # noqa: E731
        self.assertLess(abs(z(x)), 3.5)
        self.assertGreater(z(np.subtract(filled, x)), 5)            # the old measure adds a profit out of nothing

    def test_martingale_prices_give_no_gross_profit(self):
        rng, x = np.random.default_rng(3), []
        for _ in range(3000):
            n = 200
            t = np.sort(rng.uniform(302, 23400, n))
            p = 100 + np.cumsum(rng.normal(0, .1, n))
            k = I.Tape(t, p, np.ones(n), t, p - .01, p + .01, np.full(n, 1e6), np.full(n, 1e6))
            r = S(ORDER, k, FEE)
            if r.qty:
                x.append(r.pnl + r.stress)
        z = np.mean(x) / (np.std(x) / math.sqrt(len(x)))
        self.assertGreater(len(x), 1500)
        self.assertLess(abs(z), 3.5)


class Roster(unittest.TestCase):
    ROSTER = {"2026-01-02": {"A": 9e5}, "2026-01-05": {"A": 9e5, "NEW": 9e6}}

    def test_the_file_of_the_day_is_out_of_reach(self):
        self.assertEqual(I.roster_before(self.ROSTER, "2026-01-05"), {"A": 9e5})
        with self.assertRaises(I.MissingData):
            I.roster_before(self.ROSTER, "2026-01-02")

    def test_the_decision_cannot_receive_a_roster(self):
        self.assertEqual(list(inspect.signature(I.decide).parameters), ["day", "sent", "equity"])
        self.assertEqual(set(I.Stock.__annotations__), {"atr", "open_volume", "sip_open_volume", "tape", "bar"})
        used = set(I.decide.__code__.co_names) | set(I.opening.__code__.co_names) | set(I.shortlist.__code__.co_names)
        self.assertFalse(used & {"finra_symbols", "roster_before", "coverage"})


class Missing(unittest.TestCase):
    K = tape([(310, 100, 1)], [(300, 99.98, 100, 1e6, 1e6), (23100, 101, 101.04, 1e6, 1e6)])

    def test_fees(self):
        with self.assertRaises(TypeError):
            S(ORDER, self.K)                               # there is no default
        with self.assertRaises(I.MissingData):
            S(ORDER, self.K, None)
        with self.assertRaises(I.MissingData):
            S(ORDER, self.K, lambda n, p: math.nan)
        f = I.Fees([("2024-01-01", 8.0), ("2024-05-22", 27.8)], [("2024-01-01", .000166)], "2026-12-21")
        self.assertAlmostEqual(f.on("2024-05-21")(100, 50), 100 * 50 * 8e-6 + .0166)
        self.assertAlmostEqual(f.on("2024-05-22")(100, 50), 100 * 50 * 27.8e-6 + .0166)
        for d in ("2023-12-29", "2026-12-22"):
            with self.assertRaises(I.MissingData):
                f.on(d)
        with self.assertRaises(I.MissingData):
            I.Fees([], [("2024-01-01", 0)], "2026-12-21")

    def test_market_data(self):
        for k in (tape([], [(300, 1, 2, 1, 1)]), tape([(310, 100, 1)], [])):
            with self.assertRaises(I.MissingData):
                S(ORDER, k, FEE)
        for row in ((310, math.nan, 1), (310, -1, 1), (310, 100, -5)):
            with self.assertRaises(I.MissingData):
                tape([row], [])
        one = np.ones(1)
        with self.assertRaises(ValueError):
            I.Tape(one, one, one, one, one, one, one, one, seen=np.array([math.nan]))
        with self.assertRaises(I.MissingData):
            I.decide({"X": I.Stock(math.nan, 1, 1, self.K)}, 302, 1e5)

    def test_statistics(self):
        x, y = np.random.default_rng(0).normal(size=(200, 5)), np.arange(200.)
        for bx, by in ((x[:50], y[:50]), (x, np.where(y == 3, np.nan, y)), (np.where(np.arange(5) == 2, np.nan, x), y)):
            with self.assertRaises(I.MissingData):
                I.scores(bx, by, x)
        with self.assertRaises(I.MissingData):
            I.holm({"a": math.nan})

    def test_preflight_refuses_before_any_profit(self):
        f, e = I.Fees([("2024-01-01", 8)], [("2024-01-01", 0)], "2024-12-31"), {"2024-01-02": set("ABCD")}
        I.preflight(["2024-01-02"], f, e, e, {"ok": True})
        for days, el, data, cov in ((["2025-01-02"], {"2025-01-02": {"A"}}, {"2025-01-02": {"A"}}, True), (["2024-01-02"], {}, e, True),
                                    (["2024-01-02"], e, {"2024-01-02": set("ABC")}, True), (["2024-01-02"], e, e, False), ([], e, e, True)):
            with self.assertRaises(I.MissingData):
                I.preflight(days, f, el, data, {"ok": cov})


class Overnight(unittest.TestCase):
    def case(self, nxt):
        return S(ORDER, tape([(310, 100, 1), (400, 99, 1)], [(300, 99.99, 100, 1e6, 1e6), (400, 99, 99.1, 1e6, 1e6)]), FEE, [(400, 23400)], next_day=nxt)

    def test_only_force_carries_and_the_loss_is_real(self):
        r = self.case(morning(40))
        self.assertEqual((r.reason, r.carried), ("forced_overnight", 9900))
        self.assertLess(r.pnl, -5900)
        self.assertLess(self.case(I.WORTHLESS).pnl, -9900)                    # worthless next day is allowed, and counted
        for bad in (None, "gone", tape([(0, 40, 1)], [(0, 40, 41, 100, 100)])):
            with self.assertRaises(I.MissingData):
                self.case(bad)

    def test_a_normal_trade_never_carries(self):
        rng = np.random.default_rng(6)
        for _ in range(200):
            t = np.sort(rng.uniform(300, 23400, 400))
            p = 100 + np.cumsum(rng.normal(0, .05, 400))
            r = S(ORDER, I.Tape(t, p, np.ones(400), t, p - .01, p + .01, np.full(400, 1e6), np.full(400, 1e6)), FEE)
            self.assertEqual(r.carried, 0)

    def test_unprotected_loss_adds_all_lots_and_spans_a_halt(self):
        k = tape([(1, 1, 1)], [(300, 100, 100.1, 1, 1), (301, 95, 95.1, 1, 1), (900, 80, 80.1, 1, 1), (901, 10, 11, 1, 1)])
        lots = [(300, 10, 100.0, .05), (300.5, 10, 100.0, .05)]
        self.assertAlmostEqual(I.unprotected(lots, k), 20 * -5)
        self.assertAlmostEqual(I.unprotected(lots, k, [(301.5, 900)]), 20 * -20)


class Round16(unittest.TestCase):
    """ChatGPT's eight notes on the engine, round 14. Each number is worked by hand. Notes 5
    (all lots together), 7 (fees) and 8 (delays) are covered above and in the registration."""

    def busy(self, a=1000, b=1700, before=100.5, after=95.0):
        """An active tape with silence from ``a`` to ``b`` while old quotes keep repeating."""
        t = np.r_[np.arange(300, a, 20), np.arange(b, 23400, 20)].astype(float)
        q = np.arange(300, 23400, 2).astype(float)
        bid = np.where(q < b, before, after)
        return I.Tape(t, np.where(t < b, before, after), np.ones(len(t)), q, bid, bid + .01, np.full(len(q), 1e6), np.full(len(q), 1e6))

    def test_1_a_halt_nobody_reported_still_blocks_fills(self):
        o = I.Order("X", 302, 100.0, 101.0, 100.0, 100, (0,) * 5)            # far stop: held into the halt
        k = self.busy()
        k = I.Tape(k.t, np.where(k.t < 980, 99.0, k.p), k.s, k.qt, k.bid, k.ask, k.bs, k.as_)      # triggered by the last trade before it
        r = I.simulate(o, k, FEE, react=30)                                  # our order arrives inside the silence
        self.assertEqual(r.entry[0][0], 1700)
        self.assertAlmostEqual(r.entry[0][2], 95.01 * (1 + I.SLIP))
        old = I.simulate(o, k, FEE, react=30, infer=False)
        self.assertLess(old.entry[0][0], 1700)                               # what the engine did before
        official = I.simulate(o, k, FEE, [(5000, 6000)], react=30)           # a list that misses it does not switch it off
        self.assertEqual(official.entry[0][0], 1700)

    def test_2_each_lot_waits_only_for_its_own_stop(self):
        q = [(300, 101.1, 101.2, 9e4, 500), (330, 101.1, 101.2, 9e4, 0), (400.9, 99.9, 101.3, 9e4, 200), (401, 99.9, 100, 9e4, 0),
             (402.5, 99.0, 99.1, 9e4, 0), (403, 98, 98.1, 9e4, 0)]
        o = I.Order("X", 302, 101.0, 101.9, 5.0, 100, (0,) * 5)
        r = S(o, tape([(303, 101.2, 1), (400, 100, 1)], q), FEE, react=1, share=.10)
        self.assertEqual([(t, n) for t, n, *_ in r.entry], [(304, 50), (400.9, 20)])
        self.assertEqual([(t, n) for t, n, *_ in r.exit], [(401, 50), (402.9, 20)])
        self.assertAlmostEqual(r.exit[0][2], 99.9 * (1 - I.SLIP))
        self.assertAlmostEqual(r.exit[1][2], 99.0 * (1 - I.SLIP))

    def test_3_an_old_quote_fills_nothing(self):
        for age, status in ((I.MAX_QUOTE_AGE, "filled"), (I.MAX_QUOTE_AGE + .01, "not_filled")):
            k = tape([(310, 100, 1)], [(311 - age, 99.9, 100, 1e6, 1e6)] + [(t, 101, 101.1, 1e6, 1e6) for t in (23100,)])
            self.assertEqual(S(ORDER, k, FEE, react=1, max_age=I.MAX_QUOTE_AGE).status, status)
        k = tape([(310, 100, 1)], [(300, 99.9, 100, 1e6, 1e6), (330, 100, 100.1, 1e6, 1e6), (23100, 101, 101.1, 1e6, 1e6)])
        self.assertEqual(S(ORDER, k, FEE, max_age=5).entry[0][0], 330)        # waits for the next one

    def test_4_nothing_before_the_bell_enters_the_opening_range(self):
        day = [(1, 100, 1000), (150, 100.5, 1000), (299, 101, 1000)]
        q = [(250, 100.9, 100.92, 500, 500)]
        self.assertEqual(I.opening(tape([(-600, 90, 5e4), (-.001, 105, 2e4)] + day, q)), I.opening(tape(day, q)))
        self.assertEqual(I.opening(tape([(0, 99, 5)] + day, q))["open"], 99)   # the bell itself counts
        self.assertIsNone(I.opening(tape([(-5, 90, 5e4)], q)))

    def test_6_the_next_morning_has_a_limited_book(self):
        halted = tape([(310, 100, 1), (400, 99, 1)], [(300, 99.99, 100, 1e6, 1e6), (400, 99, 99.1, 1e6, 1e6)])
        nxt = tape([(0, 60, 1)], [(0, 60, 60.1, 400, 1), (10, 55, 55.1, 300, 1), (20, 50, 50.1, 1e6, 1)])
        r = S(ORDER, halted, FEE, [(400, 23400)], next_day=nxt, share=.10, react=1)
        self.assertEqual([(t - I.NEXT_DAY, n) for t, n, *_ in r.exit], [(1, 40), (10, 30), (20, 30)])
        self.assertAlmostEqual(sum(n * p for _, n, p, _ in r.exit), (40 * 60 + 30 * 55 + 30 * 50) * (1 - I.SLIP))
        self.assertGreater(r.stress, 0)


class Rehearsal(unittest.TestCase):
    def test_small_study_runs_through_the_whole_engine(self):
        r = R.study("null", 2, sessions=60, train=40, stocks=40, draws=100, procs=1)
        self.assertEqual(len(r["single_tests_below_5pct"]), 16)
        self.assertGreater(r["trades"], 200)

    def test_registration_matches_the_code(self):
        with open(os.path.join(os.path.dirname(I.__file__), "prereg", "stocks-in-play.draft.json"), encoding="utf-8") as f:
            c = json.load(f)["constants"]
        self.assertEqual(c, {k: getattr(I, k) for k in c})
        self.assertGreaterEqual(set(c), {"TOP", "RISK", "TAKE", "REACT", "REFILL", "PROTECT", "SLIP", "HALT_GAP", "MAX_QUOTE_AGE"})


if __name__ == "__main__":
    unittest.main()
