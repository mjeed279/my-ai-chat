"""The ledger against cases worked out by hand.   python -m unittest discovery.test_honest"""
import types
import unittest

import numpy as np

from discovery.honest import EQUITY, Ledger, told

DAYS = np.array([str(d) for d in np.busday_offset("2020-01-06", np.arange(8))])


def ledger(ao, ac, o=None, c=None, factor=None, morning=None):
    """One share, eight days, flat at 100 where nothing is said."""
    f = np.ones((8, 1)) if factor is None else np.array(factor, float).reshape(8, 1)
    col = lambda x, k=100.0: np.array([k if v is None else v for v in x], float).reshape(8, 1)                         # noqa: E731
    raw, o = col(c or [None] * 8), col(o or [None] * 8)
    p = types.SimpleNamespace(days=DAYS, names=np.array(["X"]), c=raw * f, raw=raw, o=o * f, ret=np.vstack([[np.nan], raw[1:] / raw[:-1] - 1]))
    x = {"ao": col(ao) * f, "ac": col(ac) * f, "vo": np.full((8, 1), 1e12), "vc": np.full((8, 1), 1e12)}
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
    def go(self, led, w, t=2):
        g, c, notes, *_ = led.run(wish(t, w), np.array([1, 2, 3, 4]), base=0.0, push=0.0)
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

    def test_no_opening_auction_no_trade(self):
        g, n = self.go(ledger(put(3, np.nan), FLAT), .1)
        self.assertEqual((g.sum(), n["trades"], n["no_opening_auction"]), (0, 0, 1))

    def test_no_trade_on_the_day_of_a_split(self):
        g, n = self.go(ledger(put(3, 50), put(3, 60), factor=[.5, .5, .5, 1, 1, 1, 1, 1]), .1)
        self.assertEqual((g.sum(), n["trades"], n["no_trade_split_or_dividend"]), (0, 0, 1))

    def test_split_while_stuck_changes_the_number_of_shares(self):
        led = ledger([None, None, None, 100, 55, None, None, None], put(3, np.nan), factor=[.5, .5, .5, .5, 1, 1, 1, 1])
        self.assertTrue(np.allclose(self.go(led, .1)[0], [0, 0, 1000, 0]))                            # 100 shares at 100 became 200 at 55

    def test_shares_come_from_the_morning_price(self):
        g, n = self.go(ledger(put(3, 200), put(3, 210), morning=put(3, 200), o=put(3, 200), c=put(3, 210)), .1)
        self.assertTrue(np.allclose(g, [0, 500, 0, 0]))                                               # 50 shares, not 100

    def test_fall_counts_from_the_starting_balance(self):
        self.assertEqual(told(np.array([-.02, .01, -.03, .05]), DAYS[:4])["drawdown_pct"], 4.0)


if __name__ == "__main__":
    unittest.main()
