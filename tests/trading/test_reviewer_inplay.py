"""ChatGPT's research review batch R-REV-03 and 04 (2026-12-23)."""
import unittest

import numpy as np

from trading import inplay as I

SENT = 305.0


def stock(day, i, future):
    """An invented stock. ``future`` rewrites everything that happened, or arrived, after SENT."""
    g, f = np.random.default_rng([day, i]), np.random.default_rng([future, day, i])
    n, m = 400, 300
    t, qt, ft = np.sort(g.uniform(0, 300, n)), np.sort(g.uniform(0, 300, n)), np.sort(g.uniform(SENT + 1e-6, 23000, m))
    p, mid, lag, qlag = 20 + np.cumsum(g.normal(.002, .01, n)), 20 + np.cumsum(g.normal(.002, .01, n)), g.uniform(0, 8, n), g.uniform(0, 8, n)
    s, late, qlate = g.integers(1, 500, n).astype(float), t + lag > SENT, qt + qlag > SENT
    p, s, mid = np.where(late, f.uniform(1, 90, n), p), np.where(late, f.integers(1, 9999, n), s), np.where(qlate, f.uniform(1, 90, n), mid)
    j = lambda a, b: np.concatenate([a, b])  # noqa: E731
    bid = j(mid - .01, f.uniform(1, 90, m))
    k = I.Tape(j(t, ft), j(p, f.uniform(1, 90, m)), j(s, f.integers(1, 9999, m).astype(float)), j(qt, ft), bid, bid + f.uniform(.01, 1) * (np.arange(n + m) >= n) + .02 * (np.arange(n + m) < n),
               f.uniform(1, 9e4, n + m), f.uniform(1, 9e4, n + m), j(t + lag, ft), j(qt + qlag, ft))
    bar = (float(g.uniform(1e3, 1e5)), 303.0) if i % 2 else (float(f.uniform(1, 1e9)), SENT + .1) if i % 10 == 0 else None
    return I.Stock(1.0, 1000.0, 5e4, k, *([bar] if "bar" in I.Stock.__dataclass_fields__ else []))


def tape(trades, quotes, size=1e4):
    t, q = np.array(trades, float), np.array(quotes, float)
    one = np.ones(len(q))
    return I.Tape(t, np.full(len(t), 10.0), np.full(len(t), 100.0), q, 9.99 * one, 10.0 * one, size * one, size * one)


class Reviewer(unittest.TestCase):
    def test_r_rev_03_nothing_after_the_decision_changes_it(self):
        orders = 0
        for day in range(60):
            a, b = (I.decide({f"S{i:02}": stock(day, i, future) for i in range(30)}, SENT, 1e5) for future in (1, 2))
            self.assertEqual(repr(a), repr(b))                  # names, triggers, limits, sizes, features, refusals
            orders += len(a[0])
        self.assertGreater(orders, 300)

    def test_r_rev_04_no_share_trades_inside_a_halt(self):
        """The quotes go on through the silence; the first fill still waits for the resumption."""
        k = tape([990, 1000, *range(1600, 23400, 100)], [*np.arange(999, 1600, 1.0), 1600.5, 1601.5])
        halts = I.infer_halts(k.t)
        self.assertIn((1000.0, 1600.0), halts)             # the silence before the first trade counts too (note 194)
        for side in (1, -1):
            f = I.take(side, 1001.0, 2000.0, 10, k, halts)
            self.assertGreaterEqual(f[0][0], 1600.5)
            self.assertEqual(I.take(side, 1001.0, 1599.0, 10, k, halts), [])

    def test_r_rev_04_the_end_of_the_halt_is_not_known_early(self):
        """Two tapes equal until 1300 s, one resumes at 1600 and one at 1900: no difference before."""
        cut = lambda end: [x for x in I.take(1, 1001.0, 3000.0, 10, *(lambda k: (k, I.infer_halts(k.t)))(tape([990, 1000, *range(end, 23400, 100)], [999, 1002, 1100, 1300, end + .5]))) if x[0] < 1600]  # noqa: E731
        self.assertEqual((cut(1600), cut(1900)), ([], []))

    def test_r_rev_04_an_old_quote_fills_nothing(self):
        k = tape(range(0, 23400, 100), [1000.0, 1050.0])
        self.assertEqual(I.take(1, 1006.0, 1049.0, 10, k), [])
        self.assertEqual(I.take(1, 1006.0, 1100.0, 10, k)[0][0], 1050.0)
        k = tape([1000, 1600, *range(1700, 23400, 100)], [1599.0, 1603.0])      # fresh by age, but from before the resumption
        self.assertEqual(I.take(1, 1601.0, 1700.0, 10, k, [(1000.0, 1600.0)])[0][0], 1603.0)

    def test_r_rev_04_a_part_is_a_part(self):
        k = tape(range(0, 23400, 100), [1000.0, 1001.0, 1070.0], size=300)
        f = I.take(1, 1000.0, 1060.0, 100, k)
        self.assertEqual(sum(n for _, n, *_ in f), 30)          # 10% of what is shown, once per minute at one price
        self.assertEqual(sum(n for _, n, *_ in I.take(1, 1000.0, 1080.0, 100, k)), 60)


if __name__ == "__main__":
    unittest.main()
