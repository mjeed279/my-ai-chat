import unittest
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
        if "corporate-actions" in url:
            return {"corporate_actions": {"cash_mergers": [{"acquiree_symbol": "GONE", "effective_date": "2026-10-13"}]}}
        syms = q["symbols"].split(",")
        half = syms[1::2] if "page_token" in q else syms[::2]
        if q["timeframe"] == "1Day":
            out = {s: self.daily[s] for s in half if s in self.daily}
        else:
            out = {s: [self.opening(s, q["start"][:10], q["feed"])] for s in half if s in self.daily}
        return {"bars": out, "next_page_token": None if "page_token" in q else "x"}


@unittest.skipUnless(HAVE, "needs numpy")
class ScannerData(unittest.TestCase):
    def test_departed_tickers_and_paging(self):
        pages = [{"corporate_actions": {"cash_mergers": [{"acquiree_symbol": "ABC", "acquirer_symbol": "BIG", "effective_date": "2026-03-01"}],
                                        "name_changes": [{"old_symbol": "OLD", "new_symbol": "NEW", "process_date": "2026-04-01"}]}, "next_page_token": "x"},
                 {"corporate_actions": {"worthless_removals": [{"symbol": "ZERO", "process_date": "2026-05-01"}, {"symbol": "12345X10", "process_date": "2026-05-01"}]}}]

        class C:
            def get(self, url):
                return pages.pop(0)
        self.assertEqual(D.Identity(D.actions(C(), "t", "a", "b")).departed, {"ABC": "2026-03-01", "OLD": "2026-04-01", "ZERO": "2026-05-01"})

    def test_fund_names(self):
        for n in ("SPDR S&P 500 ETF", "Defiance Daily Target 2X Short RKLB ETF", "ARK 21Shares Bitcoin ETF", "Grayscale Bitcoin Trust", "ACME Corp Warrants", "SPAC Units", "Acme 5% Preferred"):
            self.assertTrue(D.FUND.search(n), n)
        for n in ("UNITED RENTALS INC COMMON STOCK", "Energy Transfer LP Common Units", "Ultra Clean Holdings Inc", "Unit Corporation", "Daily Journal Corp", "Northern Trust Corporation"):
            self.assertFalse(D.FUND.search(n), n)

    def test_unnamed_tickers_are_kept_and_reported(self):
        a = [{"symbol": "AAA", "status": "active", "exchange": "NYSE", "name": "A Inc"}, {"symbol": "ETFX", "status": "inactive", "exchange": "NASDAQ", "name": "X ETF"},
             {"symbol": "OTCA", "status": "active", "exchange": "OTC", "name": "O Inc"}, {"symbol": "OTCB", "status": "active", "exchange": "OTC", "name": "B Inc"}]
        self.assertEqual(D.candidates(a, {"GONE": "2026-01-01", "ETFX": "2026-01-01", "OTCB": "2026-01-01"}), ({"AAA", "GONE", "OTCA", "OTCB"}, {"GONE"}))

    def test_rename_and_reused_ticker(self):
        w = D.Identity({"name_changes": [{"old_symbol": "FB", "new_symbol": "META", "process_date": "2022-06-09"}],
                        "cash_mergers": [{"acquiree_symbol": "TWTR", "effective_date": "2022-10-28"}]})
        self.assertEqual(w.owner("META", "2022-06-20", "2022-06-09"), "META")
        self.assertEqual(w.owner("META", "2022-06-20", "2022-06-08"), "FB")
        self.assertEqual(w.owner("FB", "2022-06-08", "2022-06-01"), "FB")
        self.assertIsNone(w.owner("FB", "2025-01-10", "2022-06-01"))          # a later FB is another company
        self.assertEqual(w.owner("TWTR", "2022-10-28", "2022-10-01"), "TWTR")
        self.assertIsNone(w.owner("TWTR", "2023-05-01", "2022-10-28"))
        chain = D.Identity({"name_changes": [{"old_symbol": "A", "new_symbol": "B", "process_date": "2026-01-10"}, {"old_symbol": "B", "new_symbol": "C", "process_date": "2026-01-20"},
                                             {"old_symbol": "X", "new_symbol": "A", "process_date": "2026-01-20"}]})
        self.assertEqual([chain.owner("C", "2026-01-30", f"2026-01-{d}") for d in ("25", "15", "05")], ["C", "B", "A"])
        self.assertEqual([chain.owner("A", "2026-01-30", f"2026-01-{d}") for d in ("25", "15", "05")], ["A", "X", "X"])

    def test_only_splits_known_that_day_count(self):
        days = [f"2026-01-{i:02d}" for i in range(1, 21)]
        raw = {"S": {d: bar(o=8, h=9, l=7, c=8, v=3_000_000) for d in days}}
        later = D.Identity(splits={"forward_splits": [{"symbol": "S", "new_rate": 4, "old_rate": 1, "ex_date": "2026-01-18"}]})
        self.assertEqual(D.eligible(raw, days, 14, later), ["S"])                # $8 then; the later 4:1 split would have hidden it at $2
        for d in days[17:]:
            raw["S"][d] = bar(o=2, h=2.25, l=1.75, c=2, v=12_000_000)
        self.assertEqual(D.eligible(raw, days, 18, later), [])                   # after the split it is a $2 stock
        b = later.past(lambda t, d: raw[t].get(d), "S", days[18], days[4:18])
        self.assertEqual({(x["c"], x["v"]) for x in b}, {(2.0, 12_000_000.0)})   # no false jump at the split
        rev = D.Identity(splits={"reverse_splits": [{"symbol": "S", "new_rate": 1, "old_rate": 10, "ex_date": "2026-01-18"}]})
        self.assertEqual(rev.shares({"S"}, "2026-01-18", "2026-01-17"), .1)
        self.assertEqual(rev.shares({"S"}, "2026-01-17", "2026-01-16"), 1.0)
        div = D.Identity(splits={"stock_dividends": [{"symbol": "S", "rate": .05, "ex_date": "2026-01-18"}]})
        self.assertAlmostEqual(div.shares({"S"}, "2026-01-18", "2026-01-17"), 1.05)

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
        r = D.run(cl, assets, sessions, 100, log=lambda *a, **k: None, busy=lambda: False)
        self.assertEqual(len(r["sessions"]), 3)
        self.assertEqual(r["ever_eligible_not_active_today"], ["GONE"])
        x = r["sessions"][sessions[-1]]
        self.assertEqual((x["eligible"], x["not_active_today"], x["not_in_asset_list"]), (61, 1, 1))
        self.assertIn("No profit was computed", D.summary(r))
        with self.assertRaises(SystemExit):
            D.run(cl, assets, sessions, 100, log=lambda *a, **k: None, busy=lambda: True)


if __name__ == "__main__":
    unittest.main()
