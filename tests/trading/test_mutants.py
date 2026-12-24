"""Edges that no other test looked at: each of these was written for a change of the code that every
test had passed (tests/trading/mutate.py)."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from trading import closer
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


class Closer(unittest.TestCase):
    """The independent closer: the moment at which it acts, and what counts as watching."""

    def reason(self, late, bare=None, alone=None, qty=5):
        close, now = T + timedelta(hours=5), T
        r = SimpleNamespace(now=lambda: now, covered=lambda b: bare is None, log=lambda *a, **k: None)
        c = closer.Closer(r, lambda: alone is None)
        c.bare_since, c.alone_since = bare and now - bare, alone and now - alone
        return c.reason(SimpleNamespace(qty=qty), now + late if late else close)

    def test_each_limit_is_the_moment_itself(self):
        us = timedelta(microseconds=1)
        self.assertEqual((self.reason(closer.LEAD), self.reason(closer.LEAD + us)), ("close", None))
        self.assertEqual((self.reason(None, bare=closer.GRACE), self.reason(None, bare=closer.GRACE - us)), ("bare", None))
        self.assertEqual((self.reason(None, alone=closer.ALONE), self.reason(None, alone=closer.ALONE - us)), ("alone", None))
        self.assertIsNone(self.reason(closer.LEAD, qty=0))

    def test_what_counts_as_watching(self):
        a, b = datetime(2026, 1, 20, 15, tzinfo=timezone.utc), datetime(2026, 1, 20, 16, tzinfo=timezone.utc)
        ev = lambda s, kind, **k: {"t": (a + timedelta(seconds=s)).isoformat(), "kind": kind, **k}  # noqa: E731
        full = [ev(0, "closer_watching"), *(ev(s, "closer_seen") for s in range(60, 3600, 60)), ev(3600, "closer_done")]
        self.assertEqual(closer.coverage([full], a, b), {"eligible": True, "gaps": []})
        late = [[ev(60, "closer_watching"), *full[2:]]]                                          # exactly the time allowed
        self.assertEqual([(g["seconds"], closer.coverage(late, a, b)["eligible"]) for g in closer.coverage(late, a, b)["gaps"]], [(60, True)])
        self.assertFalse(closer.coverage([[ev(61, "closer_watching"), *full[3:]]], a, b)["eligible"])
        # a run that says at 30:30 that it has been blind since 29:30 last watched at its mark of 30:00, and one blind since 30:20 until then
        for since, gap in ((1770, 90), (1820, 70)):
            blind = [*full[:31], ev(1850, "closer_blind", since=(a + timedelta(seconds=since)).isoformat()), ev(1890, "closer_sees"), *full[32:]]
            self.assertEqual([g["seconds"] for g in closer.coverage([blind], a, b)["gaps"]], [gap])
        handed = [*full[:31], ev(1850, "closer_handoff", blind=True)]                             # it saw nothing at the end: the mark before counts
        self.assertEqual(closer.coverage([handed], a, b)["gaps"][0]["from"], (a + timedelta(seconds=1800)).isoformat())
        self.assertEqual(closer.coverage([[*full[:31], ev(1850, "closer_handoff", blind=False)]], a, b)["gaps"][0]["from"], (a + timedelta(seconds=1850)).isoformat())


if __name__ == "__main__":
    unittest.main()
