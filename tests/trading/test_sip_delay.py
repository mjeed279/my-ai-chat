import unittest
from datetime import date, timedelta

from trading import sip_delay as D
from trading.guard import LiveTradingBlocked


class Fake:
    """A clock that moves only when the probe sleeps, and a server with a 15-minute wall."""

    def __init__(self, start_min, wall=15.0, extra=0.0, pages=1, trades_wall=None, late_trades=0):
        self.calls, self.t = [], 0.0
        self.p = D.Probe("PKTEST", "s", date(2026, 12, 22), http=self.http, now=lambda: self.base + timedelta(seconds=self.t),
                         sleep=self.sleep, clock=lambda: self.t)
        self.base = self.p.at(start_min)
        self.wall, self.extra, self.pages = wall, extra, pages
        self.trades_wall, self.late_trades = trades_wall or wall, late_trades

    def sleep(self, s):
        self.t += s

    def http(self, url, headers):
        self.calls.append((self.t, url))
        self.t += 0.2
        age = (self.base + timedelta(seconds=self.t) - self.p.at(5)).total_seconds() / 60
        if "feed=sip" in url and age < (self.trades_wall if "/trades" in url else self.wall):
            return 403, {"message": "subscription does not permit querying recent SIP data"}
        if "/trades" in url:
            n = int(url.split("page_token=")[1]) if "page_token=" in url else 1
            return 200, {"trades": {"QQQ": [{}] * (7 + (self.late_trades if age > 30 else 0))}, "next_page_token": str(n + 1) if n < self.pages else None}
        v = 1000 if age < self.wall + 3 else 1000 * (1 + self.extra)
        return 200, {"bars": {s: [{"v": v}] for s in D.SYMBOLS}}


class SipDelay(unittest.TestCase):
    def test_finds_the_first_moment_and_checks_completeness(self):
        f = Fake(-5, extra=0.02)
        r = f.p.run()
        self.assertLess(r["iex_bar"]["after_window_s"], 5)
        self.assertGreaterEqual(r["sip_bar"]["after_window_s"], 899)
        self.assertLess(r["sip_bar"]["after_window_s"], 900 + D.GAP + 1)
        self.assertAlmostEqual(r["sip_bar"]["largest_volume_change"], 0.02)
        self.assertEqual(r["sip_trades"]["trades"], 7)
        self.assertIn("refused", D.summary(r))

    def gentle(self, t, f):
        """15 s apart as before; only where the moment is expected one a second, never 60 in a minute (the plan allows 200)."""
        bands = [((f.p.at(5) - f.base).total_seconds() + a, (f.p.at(5) - f.base).total_seconds() + b) for a, b in D.BANDS.values()]
        for a, b in zip(t, t[1:]):
            self.assertGreaterEqual(b - a, D.FINE - 1e-6 if any(lo <= b <= hi for lo, hi in bands) else D.GAP - 1e-6, (a, b))
        self.assertLessEqual(max(sum(a <= x < a + 60 for x in t) for a in t), 55)

    def test_never_more_than_four_requests_a_minute_outside_the_expected_moment(self):
        f = Fake(-5, wall=22)
        f.p.run()
        t = [c[0] for c in f.calls]
        self.gentle(t, f)

    def test_late_start_still_measures_sip(self):
        r = Fake(15).p.run()
        self.assertNotIn("iex_bar", r)
        self.assertIsNotNone(r["sip_bar"])

    def test_never_available(self):
        r = Fake(0, wall=600).p.run()
        self.assertIsNone(r["sip_bar"])
        self.assertIn("not measured", D.summary(r))

    def test_every_page_is_counted_and_a_cut_answer_says_so(self):
        """The token was never read: 7 trades were reported for any number of them."""
        f = Fake(15, pages=3)
        r = f.p.run()["sip_trades"]
        self.assertEqual((r["trades"], r["pages"], r["complete"]), (21, 3, True))
        t = [c[0] for c in f.calls]
        self.gentle(t, f)
        r = Fake(15, pages=99).p.run()["sip_trades"]
        self.assertEqual((r["pages"], r["complete"]), (D.PAGES, False))
        self.assertLess(r["after_window_s"], 900 + 2 * D.GAP + 1)           # the first page still says when

    def test_the_moment_is_an_interval(self):
        b = Fake(-5).p.run()["sip_bar"]
        self.assertLess(b["not_before_s"], 900)
        self.assertGreaterEqual(b["after_window_s"], 899.7)
        self.assertLessEqual(b["after_window_s"] - b["not_before_s"], D.FINE + .5)            # 15 seconds before
        t = Fake(-5, trades_wall=15.2).p.run()["sip_trades"]
        self.assertLessEqual(t["after_window_s"] - t["not_before_s"], D.FINE + .5)
        self.assertIsNone(Fake(25).p.run()["sip_bar"]["not_before_s"])      # nobody asked while it was not there

    def test_the_trades_never_borrow_the_refusal_of_the_bars(self):
        """First trades request answered at once: it carried the last refusal of the bars as its own."""
        f = Fake(-5)
        r = f.p.run()
        self.assertIsNotNone(r["sip_bar"]["not_before_s"])
        self.assertEqual([x["status"] for x in r["requests"] if x["kind"] == "sip_trades"], [200, 200])
        self.assertIsNone(r["sip_trades"]["not_before_s"])

    def test_the_trades_are_counted_again_later(self):
        t = Fake(-5, late_trades=2).p.run()["sip_trades"]
        self.assertEqual((t["trades"], t["trades_later"]), (7, 9))
        self.assertIsNone(Fake(15, pages=99).p.run()["sip_trades"]["trades_later"])         # cut: nothing to compare
        for body, count in (({}, None), ({"trades": None}, None), ({"trades": {}}, 0), ({"trades": {"QQQ": []}}, 0)):
            f = Fake(-5)                                    # a body without the trades is no answer; an empty list is one
            whole = f.http
            f.p.http = lambda url, h: (200, body) if "/trades" in url and f.t > 45 * 60 else whole(url, h)
            t = f.p.run()["sip_trades"]
            self.assertEqual((t["trades"], t["trades_later"]), (7, count), body)
        f = Fake(15, pages=2)                               # the same on a later page
        whole = f.http
        f.p.http = lambda url, h: (200, {}) if "page_token=2" in url else whole(url, h)
        t = f.p.run()["sip_trades"]
        self.assertEqual((t["complete"], t["trades_later"]), (False, None))
        self.assertNotIn("trades_later", D.summary(Fake(0, wall=600).p.run()))

    def test_paper_keys_only(self):
        with self.assertRaises(LiveTradingBlocked):
            D.Probe("AKLIVE", "s", date(2026, 12, 22))


if __name__ == "__main__":
    unittest.main()
