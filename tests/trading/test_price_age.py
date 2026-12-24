import unittest
from datetime import datetime, timedelta, timezone

try:
    import numpy  # noqa: F401
except ImportError:
    numpy = None


@unittest.skipIf(numpy is None, "numpy is only in the research jobs")
class Age(unittest.TestCase):
    def test_age_and_distance_from_the_market(self):
        from trading.price_age import against, look, ns
        t = datetime(2026, 12, 24, 16, 0, 10, tzinfo=timezone.utc)

        class C:
            def get(self, url):
                return {"trade": {"t": "2026-12-24T16:00:04.5Z", "p": 100.2}} if "/trades/" in url else {"quote": {"t": "2026-12-24T16:00:09.999999999Z", "bp": 100.0, "ap": 100.02}}
        r = look(C(), "QQQ", lambda: t)
        self.assertEqual((r["trade"]["age_s"], r["quote"]["age_s"]), (5.5, 0.0))
        self.assertEqual(ns("2026-12-24T16:00:09Z") % 10 ** 9, 0)
        market = [{"t": (t - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "bp": 100.0, "ap": 100.01}]
        got = against([r], market)
        self.assertEqual((got["trade"]["max"], got["trade"]["beyond_5_bps_pct"], got["quote_bid"]["max"]), (20.0, 100.0, 0.0))


if __name__ == "__main__":
    unittest.main()
