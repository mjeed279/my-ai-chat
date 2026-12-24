import unittest

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, "numpy is only in the research jobs")
class Window(unittest.TestCase):
    def test_the_worst_move_after_the_read_both_ways(self):
        from trading.move_window import S, WINDOWS, session, tell
        t = np.arange(0, 1000) * S                       # a trade a second at 100, one spike down and one up
        p = np.full(1000, 100.0)
        p[401], p[404] = 99.9, 100.2
        rows = session(t, p, 0, seconds=990)
        r = next(x for x in rows if x["down"][WINDOWS.index(1.0)] > 0)
        self.assertAlmostEqual(r["down"][WINDOWS.index(1.0)], 10)
        self.assertEqual((r["down"][0], r["up"][WINDOWS.index(2.0)]), (0.0, 0.0))      # not yet
        self.assertAlmostEqual(r["up"][WINDOWS.index(5.0)], 20)
        self.assertEqual(tell(rows)["5s"]["max"], 20.0)
        self.assertGreater(tell(rows)["5s"]["beyond_bps_pct"]["10"], 0)


if __name__ == "__main__":
    unittest.main()
