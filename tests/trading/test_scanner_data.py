import io
import unittest
import zipfile
from datetime import date, timedelta

try:
    import numpy as np
    from trading import scanner_data as D
    HAVE = True
except ImportError:
    HAVE = False


def bar(o=20.0, h=21.0, l=19.0, c=20.5, v=2_000_000, t=""):  # noqa: E741
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


class FakeClient:
    """Two pages per request, to exercise paging."""
    requests = 0

    def __init__(self, daily, opening):
        self.daily, self.opening = daily, opening

    def get(self, url):
        from urllib.parse import parse_qs, urlparse
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        self.requests += 1
        syms = q["symbols"].split(",")
        half = syms[1::2] if "page_token" in q else syms[::2]
        if q["timeframe"] == "1Day":
            out = {s: self.daily[s] for s in half if s in self.daily}
        else:
            out = {s: [self.opening(s, q["start"][:10], q["feed"])] for s in half if s in self.daily}
        return {"bars": out, "next_page_token": None if "page_token" in q else "x"}


@unittest.skipUnless(HAVE, "needs numpy")
class ScannerData(unittest.TestCase):
    def test_sec_files(self):
        page = '<a href="/files/data/fails-deliver-data/cnsfails202611a.zip">x</a> <a href="/files/other.zip">y</a>'
        self.assertEqual(list(D.ftd_links(page)), ["202611a"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("a.txt", "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE\n20261102|1|ABC|5|ABC \"INC|1.0\n"
                                "20261102|1|BRK.B|5|B|1\n20261102|1|SPY|5|SPDR S&P 500 ETF|1\nTrailer record count 3")
        self.assertEqual(D.ftd_rows(buf.getvalue()), [("20261102", "ABC", 'ABC "INC'), ("20261102", "SPY", "SPDR S&P 500 ETF")])
        self.assertTrue(D.FUND.search("SPDR S&P 500 ETF"))
        self.assertFalse(D.FUND.search("UNITED RENTALS INC COMMON STOCK"))
        with self.assertRaises(ValueError):
            D._read("https://example.com/x")

    def test_eligibility_uses_only_the_sessions_before(self):
        days = [str(i) for i in range(20)]
        daily = {"OK": {d: bar() for d in days}, "CHEAP": {d: bar(c=4) for d in days}, "THIN": {d: bar(v=10) for d in days},
                 "CALM": {d: bar(h=20.6, l=20.4) for d in days}, "NEW": {d: bar() for d in days[10:]}}
        self.assertEqual(D.eligible(daily, days, 14), ["OK"])
        daily["OK"]["14"] = bar(c=1, v=0)                    # the day itself must not matter
        self.assertEqual(D.eligible(daily, days, 14), ["OK"])

    def test_perfect_and_useless_feeds(self):
        rng = np.random.default_rng(0)
        names = [f"S{i:03d}" for i in range(200)]
        def day(noise):
            v = {s: rng.lognormal(12, 1) for s in names}
            return {"sip": {s: bar(v=v[s]) for s in names}, "iex": {s: bar(v=(v[s] * .03 if not noise else rng.lognormal(8, 1))) for s in names}}
        same = [day(False) for _ in range(14)]
        for d in same:
            for s in names:
                d["sip"][s]["v"], d["iex"][s]["v"] = 1000.0, 30.0
        c = D.compare(names, day(False), same)
        self.assertEqual((c["top5"], c["top10"], c["top20"], c["rank_corr"]), (5, 10, 20, 1.0))
        self.assertEqual(c["picked_level_gap_bps"], [0.0, 0.0])
        c = D.compare(names, day(True), same)
        self.assertLess(c["top20"], 9)

    def test_run_counts_delisted_stocks_and_stops_at_market_hours(self):
        sessions, d = [], date(2026, 9, 1)
        while len(sessions) < 31:
            if d.weekday() < 5:
                sessions.append(d.isoformat())
            d += timedelta(days=1)
        names = [f"A{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(60)]
        daily = {s: [bar(t=x + "T04:00:00Z") for x in sessions] for s in names + ["GONE"]}
        rng = np.random.default_rng(1)
        cl = FakeClient(daily, lambda s, x, f: bar(v=float(rng.integers(1, 1000))))
        assets = [{"symbol": s, "status": "active", "exchange": "NYSE", "name": s} for s in names]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("a.txt", "20260901|1|GONE|5|GONE CORP|9\n20260901|1|QQQ|5|INVESCO QQQ TRUST SERIES|9\n")
        read = lambda u: b'<a href="/files/cnsfails202609a.zip">' if u == D.FTD_PAGE else buf.getvalue()  # noqa: E731
        r = D.run(cl, assets, sessions, 100, read=read, log=lambda *a, **k: None, busy=lambda: False)
        self.assertEqual(len(r["sessions"]), 3)
        self.assertEqual(r["ever_eligible_not_active_today"], ["GONE"])
        x = r["sessions"][sessions[-1]]
        self.assertEqual((x["eligible"], x["not_active_today"], x["not_in_asset_list"]), (61, 1, 1))
        self.assertIn("No profit was computed", D.summary(r))
        import urllib.error

        def no_page(u):
            if u == D.FTD_PAGE or u.endswith("b.zip"):
                raise urllib.error.HTTPError(u, 404, "no", {}, None)
            return buf.getvalue()
        q = D.run(cl, assets, sessions, 100, read=no_page, log=lambda *a, **k: None, busy=lambda: False)
        self.assertEqual(q["ever_eligible_not_active_today"], ["GONE"])
        self.assertTrue(q["sec_problems"])
        with self.assertRaises(SystemExit):                  # never a survivors-only universe
            D.run(cl, assets, sessions, 100, read=lambda u: no_page(D.FTD_PAGE), log=lambda *a, **k: None, busy=lambda: False)
        with self.assertRaises(SystemExit):
            D.run(cl, assets, sessions, 100, read=read, log=lambda *a, **k: None, busy=lambda: True)


if __name__ == "__main__":
    unittest.main()
