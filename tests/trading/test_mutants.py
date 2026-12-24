"""Edges that no other test looked at: each of these was written for a change of the code that every
test had passed (tests/trading/mutate.py)."""
import unittest
from datetime import datetime, timedelta

from trading.live_guard import BarFilter
from trading.models import Bar

T = datetime(2026, 1, 20, 11, 0)


class Filter(unittest.TestCase):
    """The bar after an extreme one: what confirms the jump."""

    def after(self, held, then, **k):
        f = BarFilter(**k)
        bar = lambda i, c: Bar("Q", T + timedelta(minutes=i), c, c, c, c, 100)  # noqa: E731
        now = T + timedelta(minutes=9)
        self.assertEqual(f.take(bar(0, 100.0), now), [bar(0, 100.0)])
        self.assertEqual(f.take(bar(1, held), now), [])
        return [b.close for b in f.take(bar(2, then), now)]

    def test_a_close_near_the_extreme_one_confirms_it_though_it_is_no_extreme_itself(self):
        self.assertEqual(self.after(105.5, 104.8), [105.5, 104.8])
        self.assertEqual(self.after(94.5, 95.2), [94.5, 95.2])
        self.assertEqual(self.after(105.5, 103.0), [103.0])

    def test_so_does_a_farther_jump_the_same_way_and_not_the_other_way(self):
        self.assertEqual(self.after(106.0, 112.0), [106.0, 112.0])
        self.assertEqual(self.after(94.0, 88.0), [94.0, 88.0])
        self.assertEqual(self.after(106.0, 94.0), [])

    def test_the_limits_themselves(self):
        self.assertEqual(self.after(200.0, 100.0, confirm=0.5), [200.0, 100.0])                       # exactly as near as allowed
        self.assertEqual(self.after(200.0, 150.0, max_minute_move=0.5), [150.0])                       # exactly the limit is no jump


if __name__ == "__main__":
    unittest.main()
