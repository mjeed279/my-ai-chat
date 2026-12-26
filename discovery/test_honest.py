"""The ledger against cases worked out by hand.   python -m unittest discovery.test_honest"""
import contextlib
import io
import json
import os
import tempfile
import types
import unittest

import numpy as np

from discovery.calendar_nyse import sessions
from discovery.honest import EVENING, OLD, SAME_DAY, EQUITY, Incomplete, Ledger, predictions, sample, told

DAYS = np.array([str(d) for d in np.busday_offset("2020-01-06", np.arange(8))])


def ledger(ao, ac, o=None, c=None, factor=None, morning=None, vo=None, vc=None):
    """One share, eight days, flat at 100 where nothing is said."""
    f = np.ones((8, 1)) if factor is None else np.array(factor, float).reshape(8, 1)
    col = lambda x, k=100.0: np.array([k if v is None else v for v in x], float).reshape(8, 1)                         # noqa: E731
    raw, o = col(c or [None] * 8), col(o or [None] * 8)
    p = types.SimpleNamespace(days=DAYS, names=np.array(["X"]), c=raw * f, raw=raw, o=o * f, ret=np.vstack([[np.nan], raw[1:] / raw[:-1] - 1]))
    x = {"ao": col(ao) * f, "ac": col(ac) * f, "vo": col(vo or [None] * 8, 1e12), "vc": col(vc or [None] * 8, 1e12)}
    return Ledger(p, None, x, {"days": DAYS, "p912": col(morning or [np.nan] * 8, np.nan)})


def wish(t, w):
    z = np.zeros((8, 1))
    z[t] = w
    return z


FLAT = [None] * 8


def put(i, v):
    x = list(FLAT)
    x[i] = v
    return x


class Cases(unittest.TestCase):
    def go(self, led, w, t=2, on=(1, 2, 3, 4)):
        g, c, notes, *_ = led.run(wish(t, w), np.array(on), base=0.0, push=0.0)
        return g * EQUITY, notes

    def test_plain_trade_is_booked_on_the_day_it_is_made(self):
        g, n = self.go(ledger(put(3, 100), put(3, 110)), .1)                                       # 100 shares, ten dollars each
        self.assertTrue(np.allclose(g, [0, 1000, 0, 0]))
        self.assertEqual(n["trades"], 1)

    def test_short(self):
        self.assertTrue(np.allclose(self.go(ledger(put(3, 100), put(3, 110)), -.1)[0], [0, -1000, 0, 0]))

    def test_no_closing_auction_is_stuck_until_the_next_opening_auction(self):
        led = ledger([None, None, None, 100, np.nan, 60, None, None], put(3, np.nan), c=put(3, 105))
        g, n = self.go(led, .1)
        self.assertTrue(np.allclose(g, [0, 0, 0, -4000]))                                             # not +500 at the last price
        self.assertEqual((n["stuck"], n["lost"]), (1, 0))

    def test_never_sold_is_lost(self):
        led = ledger([100, 100, 100, 100] + [np.nan] * 4, put(3, np.nan))
        self.assertTrue(np.allclose(self.go(led, .1)[0], [0, -10000, 0, 0]))
        self.assertTrue(np.allclose(self.go(led, -.1)[0], [0, -20000, 0, 0]))

    def test_an_opening_print_far_from_the_tape_is_kept_at_the_worse_price(self):
        g, n = self.go(ledger(put(3, 70), put(3, 110)), .1)
        self.assertTrue(np.allclose(g, [0, 1000, 0, 0]))                                              # bought at 100, not at 70
        g, _ = self.go(ledger(put(3, 70), put(3, 110)), -.1)
        self.assertTrue(np.allclose(g, [0, -4000, 0, 0]))                                             # sold short at 70
        self.assertEqual(n["far_open"], 1)

    def test_without_the_tape_the_auction_costs_two_per_cent_more(self):
        led = ledger(put(3, 100), put(3, 110), o=put(3, np.nan))
        g, n = self.go(led, .1)
        self.assertTrue(np.allclose(g, [0, 800, 0, 0]))
        self.assertTrue(np.allclose(self.go(led, -.1)[0], [0, -1200, 0, 0]))
        self.assertEqual(n["no_tape_opening"], 1)

    def test_no_volume_is_a_small_auction_and_is_counted(self):
        for bad in (np.nan, 0.0):
            led = ledger(put(3, 100), put(3, 100), vo=put(3, bad), vc=put(3, bad))
            g, c, n, *_ = led.run(wish(2, .1), np.array([1, 2, 3]), base=0.0, push=.1)
            self.assertEqual(n["no_volume"], 2)
            self.assertGreater(c.sum() * EQUITY, 2 * 10000 * .1 * .05 * .99)                                # the push of a whole auction, twice

    def test_no_opening_auction_no_trade(self):
        g, n = self.go(ledger(put(3, np.nan), FLAT), .1)
        self.assertEqual((g.sum(), n["trades"], n["no_opening_auction"]), (0, 0, 1))

    def test_no_trade_when_the_morning_shows_a_split(self):
        led = ledger(put(3, 50), put(3, 60), o=put(3, 50), c=put(3, 60), factor=[.5, .5, .5, 1, 1, 1, 1, 1], morning=put(3, 50))
        g, n = self.go(led, .1)
        self.assertEqual((g.sum(), n["trades"], n["no_trade_gap_over_30pct"]), (0, 0, 1))

    def test_a_split_nobody_saw_is_traded_with_the_wrong_number_of_shares(self):
        led = ledger(put(3, 50), put(3, 60), o=put(3, 50), c=put(3, 60), factor=[.5, .5, .5, 1, 1, 1, 1, 1])
        self.assertTrue(np.allclose(self.go(led, .1)[0], [0, 1000, 0, 0]))                            # 100 shares counted at 100, bought at 50

    def test_an_exit_after_the_end_is_in_the_result(self):
        for price, side, want in ((80, .1, -2000), (130, .1, 3000), (80, -.1, 2000)):
            led = ledger([None, None, None, 100, price, None, None, None], put(3, np.nan))
            g, n = self.go(led, side, on=(1, 2))                                                     # day 3 is the last one judged, sold on day 4
            self.assertTrue(np.allclose(g, [0, want]))
            self.assertEqual((n["settled_after_the_end"], n["settled_after_the_end_gain"]), (1, want))
            self.assertTrue(np.allclose(self.go(led, side, on=(1, 2, 3))[0], [0, 0, want]))

    def test_no_later_data_is_a_loss(self):
        led = ledger([100] * 7 + [100], put(7, np.nan))
        self.assertTrue(np.allclose(self.go(led, .1, t=6, on=(5, 6))[0], [0, -10000]))

    def test_what_is_stuck_takes_up_room(self):
        led = ledger([None, None, None, 100, np.nan, np.nan, 100, None], put(3, np.nan))
        w = wish(2, .6)
        w[4] = .8                                                                                    # wanted while 60 % is still stuck; sold on day 6
        g, c, n, *_ = led.run(w, np.array([1, 2, 3, 4, 5]), base=0.0, push=0.0)
        self.assertEqual((n["days_cut_for_room"], n["gross_max"]), (1, 0.6))                           # no auction on day 5, so only what is stuck
        led = ledger([None, None, None, 100, None, None, None, None], put(3, np.nan))
        w = wish(2, .6)
        w[3] = .8                                                                                    # the sale is in the same auction
        g, c, n, *_ = led.run(w, np.array([1, 2, 3]), base=0.0, push=0.0)
        self.assertEqual((n["days_cut_for_room"], n["gross_max"], n["trades"]), (1, 1.0, 2))

    def test_split_while_stuck_changes_the_number_of_shares(self):
        led = ledger([None, None, None, 100, 55, None, None, None], put(3, np.nan), factor=[.5, .5, .5, .5, 1, 1, 1, 1])
        self.assertTrue(np.allclose(self.go(led, .1)[0], [0, 0, 1000, 0]))                            # 100 shares at 100 became 200 at 55

    def test_shares_come_from_the_morning_price(self):
        g, n = self.go(ledger(put(3, 125), put(3, 135), morning=put(3, 125), o=put(3, 125), c=put(3, 135)), .1)
        self.assertTrue(np.allclose(g, [0, 800, 0, 0]))                                               # 80 shares, not 100

    def test_fall_counts_from_the_starting_balance(self):
        self.assertEqual(told(np.array([-.02, .01, -.03, .05]), DAYS[:4])["drawdown_pct"], 4.0)


class Sample(unittest.TestCase):
    """Judged 2020-06-29 to 2020-07-10 (3 July: closed), settled until 2020-07-24."""

    def setUp(self):
        self.days = np.array(sessions("2020-06-15", "2020-07-24"))
        shape = (len(self.days), 1000)
        self.x = {"pred": np.ones(shape), "universe": np.ones(shape, bool), "prices": {k: np.ones(shape) for k in EVENING + SAME_DAY}}

    def go(self, days=None, **k):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return sample("2020-06-29", "2020-07-10", "2020-07-24", self.days if days is None else days, **(self.x | k)), None
            except Incomplete as e:
                self.assertEqual(e.code, 3)
                r = json.loads(out.getvalue())
                self.assertEqual(r["verdict"], "INCOMPLETE")
                return None, r["why"]

    def each(self, f):
        return {n: {k: f(v) for k, v in x.items()} if n == "prices" else f(x) for n, x in self.x.items()}

    def hole(self, k, day, share=1.0, first=0.0):
        x = (self.x if k in self.x else self.x["prices"])[k].astype(float).copy()
        x[list(self.days).index(day), int(1000 * first):int(1000 * (first + share))] = np.nan
        return {k: x} if k in self.x else {"prices": self.x["prices"] | {k: x}}

    def test_whole(self):
        (on, plan), _ = self.go()
        self.assertEqual(list(plan), ["2020-06-29", "2020-06-30", "2020-07-01", "2020-07-02", "2020-07-06", "2020-07-07", "2020-07-08", "2020-07-09", "2020-07-10"])
        self.assertTrue((self.days[on + 1] == plan).all())

    def test_a_session_with_no_predictions_is_not_left_out_in_silence(self):
        self.assertEqual(self.go(**self.hole("pred", "2020-07-01"))[1], ["2020-07-02: missing data, predictions"])
        self.assertEqual(self.go(**self.hole("pred", "2020-07-01", .1))[1], ["2020-07-02: missing data, predictions"])

    def test_a_session_absent_from_the_panel(self):
        k = list(self.days).index("2020-07-07")
        cut = self.each(lambda x: np.delete(x, k, 0))
        why = self.go(np.delete(self.days, k), **cut)[1]
        self.assertEqual(why, ["2020-07-07: not in the panel", "2020-07-08: the day before it, 2020-07-07, is not in the panel"])

    def test_a_hole_in_any_table_that_is_read(self):
        for k in SAME_DAY:
            with self.subTest(k):
                why = self.go(**self.hole(k, "2020-07-08"))[1]
                self.assertIn(f"2020-07-08: missing data, {k} 0.000", why)
                self.assertEqual(len(why), 2 if k == "opening auctions" else 1)                       # those bought before would be stuck too
        for k in EVENING:
            self.assertEqual(self.go(**self.hole(k, "2020-07-07"))[1], [f"2020-07-08: missing data, {k} 0.000"])

    def test_half_is_not_enough(self):
        self.assertIn("2020-07-08: missing data, opening auctions 0.520", self.go(**self.hole("opening auctions", "2020-07-08", .48))[1])
        self.assertIsNone(self.go(**self.hole("closing auctions", "2020-07-08", .02))[1])

    def test_a_hole_may_be_named_only_in_the_years_of_development(self):
        (on, plan), _ = self.go(known=("2020-07-08",), **self.hole("closing auctions", "2020-07-08"))
        self.assertEqual(len(plan), 9)                                                                # it stays in
        self.assertIsNotNone(self.go(known=("2020-07-08",), **self.hole("pred", "2020-07-07"))[1])         # predictions are never excused
        with self.assertRaises(SystemExit) as e:
            sample("2020-06-29", "2020-07-10", "2020-07-24", self.days, **self.x, known=("2024-05-01",))
        self.assertNotIsInstance(e.exception, Incomplete)

    def test_the_groups_that_may_still_be_held(self):
        """Another thousand names are followed from the last evening on; what matters is the thousand that was bought, also ten sessions ago."""
        shape = (len(self.days), 2000)
        at = list(self.days).index
        u = np.zeros(shape, bool)
        u[:at("2020-07-10"), :1000] = True
        u[at("2020-07-10"):, 1000:] = True
        x = self.x | {"universe": u, "pred": np.ones(shape), "prices": {k: np.ones(shape) for k in EVENING + SAME_DAY}}
        self.assertIsNone(self.go(**x)[1])
        x["prices"]["opening auctions"][at("2020-07-13"):, :1000] = np.nan                               # the reviewer's case: whole for the new names only
        why = self.go(**x)[1]
        self.assertEqual(why[0], f"2020-07-13: a day to settle in, missing data, {OLD} 0.000")
        self.assertEqual(len(why), 10)
        u[:], u[:at("2020-06-30"), :1000], u[at("2020-06-30"):, 1000:] = False, True, True                    # the change in the midst of the judged days
        x["prices"]["opening auctions"][:] = 1
        x["prices"]["opening auctions"][at("2020-07-09"), :1000] = np.nan                                 # bought on the 30th, six sessions later
        self.assertEqual(self.go(**x)[1], [f"2020-07-09: missing data, {OLD} 0.000"])

    def test_the_days_to_settle_in_must_be_there(self):
        self.assertEqual(self.go(**self.hole("opening auctions", "2020-07-20"))[1], [f"2020-07-20: a day to settle in, missing data, {OLD} 0.000"])
        self.assertEqual(self.go(self.days[:-1], **self.each(lambda x: x[:-1]))[1], ["2020-07-24: a day to settle in, not in the panel"])

    def test_a_day_that_is_no_session(self):
        days = np.insert(self.days, list(self.days).index("2020-07-06"), "2020-07-03")
        self.assertIn("2020-07-03: in the panel, not in the calendar", self.go(days, **self.each(lambda x: np.insert(x, 5, x[0], 0)))[1])

    def test_a_session_without_a_trade_stays_in_the_average(self):
        led = ledger(put(3, 100), put(3, 110))
        g, *_ = led.run(wish(2, .1), np.array([1, 2, 3, 4]), base=0.0, push=0.0)
        self.assertEqual(told(g, DAYS[2:6])["bps"], 25.0)                                             # one per cent once in four sessions

    def test_predictions_that_go_on_after_the_judged_days_are_refused(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            np.savez(os.path.join(d, "pred-a.npz"), pred=np.ones((8, 1)), days=DAYS)
            json.dump({"files": {"pred-a.npz": ""}}, open(os.path.join(d, "m.json"), "w"))
            self.assertEqual(predictions(d, os.path.join(d, "m.json"), DAYS).shape, (8, 1))
            for days in (DAYS[:7], np.append(DAYS, "2020-01-16")):
                with self.assertRaises(Incomplete):
                    predictions(d, os.path.join(d, "m.json"), days)
            json.dump({"files": {"pred-a.npz": "", "pred-b.npz": ""}}, open(os.path.join(d, "m.json"), "w"))
            with self.assertRaises(Incomplete):
                predictions(d, os.path.join(d, "m.json"), DAYS)


if __name__ == "__main__":
    unittest.main()
