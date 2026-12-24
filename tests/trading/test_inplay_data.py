"""Data modules of the stock studies: units, valid trades, time, and the signal count, without network."""
import inspect
import math
import unittest
import urllib.parse
from collections import Counter

import numpy as np

from trading import inplay_data as D
from trading import scanner_data as SD
from trading import vwap_count as C
from trading import vwap_reclaim as V


class Units(unittest.TestCase):
    def test_quote_sizes_change_from_round_lots_to_shares(self):
        self.assertEqual([D.size_unit(d) for d in ("2018-08-01", "2025-10-31", "2025-11-03", "2026-12-22")], [100, 100, 1, 1])
        q = [{"t": "2025-10-31T14:00:00Z", "bp": 13.01, "ap": 13.02, "bs": 210, "as": 467}]
        self.assertEqual(D.tape("2025-10-31", [], q).as_[0], 46_700)
        q[0]["t"] = "2025-11-03T15:00:00Z"
        self.assertEqual(D.tape("2025-11-03", [], q).as_[0], 467)

    def test_time_in_summer_and_winter(self):
        for day, bell in (("2025-10-31", "13:30:00"), ("2025-11-03", "14:30:00")):
            self.assertEqual(D.seconds(day, [f"{day}T{bell}.000000001Z"])[0], 1e-9)
            self.assertTrue(D.rfc(day, 90.5).startswith(f"{day}T{bell[:3]}31:30.5"))

    def test_only_trades_that_may_set_the_last_price(self):
        tr = [{"t": "2026-01-05T14:30:01Z", "p": p, "s": 5, "c": c} for p, c in ((10, ["@"]), (99, ["@", "I"]), (98, [" ", "W"]), (11, None), (97, ["4"]), (12, ["F", "@"]))]
        self.assertEqual(list(D.tape("2026-01-05", tr, []).p), [10, 11, 12])

    def test_empty_sides_are_dropped_and_arrival_is_later(self):
        q = [{"t": f"2026-01-05T14:30:0{i}Z", "bp": b, "ap": a, "bs": 1, "as": 1} for i, (b, a) in enumerate(((1, 2), (0, 2), (1, 0), (2, 3)))]
        k = D.tape("2026-01-05", [], q, lag=2)
        self.assertEqual((list(k.qt), list(k.qseen)), ([0, 3], [2, 5]))


class Pages(unittest.TestCase):
    def test_all_pages_and_a_half_open_window(self):
        calls = []

        class Fake:
            def get(self, url):
                q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
                calls.append(q)
                n = int(q.get("page_token", 0))
                rows = [[{"t": "2026-01-05T14:30:00Z"}, {"t": "2026-01-05T14:30:59.999Z"}], [{"t": "2026-01-05T14:31:00Z"}]][n]
                return {"trades": {"A": rows}, "next_page_token": "1" if n == 0 else None}
        got = D.rows(Fake(), "trades", "A", "2026-01-05", 0, 60)
        self.assertEqual(len(got), 2)                                  # the trade at the end belongs to the next window
        self.assertEqual((len(calls), calls[0]["feed"], calls[0]["asof"]), (2, "sip", "-"))


class Count(unittest.TestCase):
    DAYS = [f"2026-{m:02d}-{d:02d}" for m in (1, 2) for d in range(1, 29)]

    def bar(self, p=50.0, v=1e6, r=1.0):
        return {"o": p, "h": p + r, "l": p - r, "c": p, "v": v}

    def test_fast_and_slow_eligibility_agree(self):
        rng, daily = np.random.default_rng(0), {}
        for i in range(120):
            p, v, r = rng.uniform(3, 60), rng.lognormal(13, 1), rng.uniform(.1, 1.5)
            daily[f"S{i}"] = {d: self.bar(p * math.exp(rng.normal(0, .02)), v * rng.uniform(.5, 2), r) for d in self.DAYS if rng.random() > (.004 if i % 3 else 0)}
        who = SD.Identity()
        fast = C.eligible(daily, self.DAYS, who)
        for i in range(V.LOOKBACK, len(self.DAYS)):
            slow = {}
            for s in daily:
                b = [daily[s].get(d) for d in self.DAYS[i - V.LOOKBACK:i]]
                ok, usd, _ = C.passes([x for x in b if x])
                if ok:
                    slow[s] = usd
            self.assertEqual(set(fast[self.DAYS[i]]), set(slow))
            for s in slow:
                self.assertAlmostEqual(fast[self.DAYS[i]][s] / slow[s], 1)
        self.assertTrue(any(fast.values()))

    def test_same_selection_as_the_engine(self):
        rng = np.random.default_rng(1)
        for _ in range(20):
            elig, now, past, day = {}, {}, [dict() for _ in range(V.LOOKBACK)], {}
            for i in range(40):
                s, usd = f"S{i:02d}", float(rng.integers(1, 4))
                first, last = 100.0, float(rng.uniform(95, 102))
                vol = float(rng.integers(1, 9) * 1000)
                hist = [float(rng.integers(0, 4) * 500) for _ in range(V.LOOKBACK)]
                elig[s], now[s] = usd, (vol, first, last)
                for p, h in zip(past, hist):
                    if h:
                        p[s] = h
                a = np.array([[0., first, first, min(first, last), min(first, last), vol / 2, first], [1740., last, max(first, last), last, last, vol / 2, last]])
                a[0, 2], a[0, 3] = first, min(first, last)
                a[0, 4] = first
                a[1, 1:5] = last
                day[s] = V.Candidate(hist, usd, 1e6, V.Bars(*a.T, a[:, 0] + 62))
            got, no = C.chosen(elig, now, past)
            want, refused = V.select(day)
            self.assertEqual([(s, r) for s, r, _ in got], want)
            self.assertEqual({k: v for k, v in no.items() if v}, dict(Counter(x["reason"] for x in refused)))

    def test_months_cover_every_day_once(self):
        m = C.months("2020-07-27", "2021-02-10")
        self.assertEqual((m[0], m[5], m[-1]), (("2020-07-27", "2020-07-31"), ("2020-12-01", "2020-12-31"), ("2021-02-01", "2021-02-10")))

    def test_the_whole_study_on_an_invented_source(self):
        """Twenty quiet sessions, then one with a fall and a reclaim: exactly one signal, found on that day."""
        days = [f"2024-03-{d:02d}" for d in (*range(4, 9), *range(11, 16), *range(18, 23), *range(25, 29))] + ["2024-04-01", "2024-04-02", "2024-04-03"]

        class Fake:
            requests = 0

            def get(self, url):
                self.requests += 1
                u = urllib.parse.urlparse(url)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                if "corporate-actions" in url:
                    return {"corporate_actions": {}}
                if u.path.endswith("/quotes"):
                    d = q["end"][:10]                         # two seconds old: one of a minute ago says nothing (note 131)
                    return {"quotes": {"AAA": [{"t": D.rfc(d, D.seconds(d, [q["end"]])[0] - 2), "bp": 98.9, "ap": 99.1, "bs": 1, "as": 1}]}}
                out = {}
                if q["timeframe"] == "1Day":
                    out["AAA"] = [{"t": f"{d}T04:00:00Z", "o": 100, "h": 101, "l": 99, "c": 100, "v": 1e6} for d in days if q["start"] <= d <= q["end"]]
                elif q["timeframe"] == "30Min":
                    out["AAA"] = [{"t": f"{d}T13:30:00Z", "o": 100, "h": 100, "l": 97, "c": 97 if d == days[-2] else 100, "v": 30_000 if d == days[-2] else 9_000}
                                  for d in days if D.rfc(d, 0) >= q["start"] and D.rfc(d, 0) <= q["end"]]
                else:
                    d = q["start"][:10]
                    out["AAA"] = [{"t": D.rfc(d, 60 * m), "o": p, "h": max(p, c), "l": min(p, c), "c": c, "v": v, "vw": c}
                                  for m, p, c, v in [(i, 100 - i / 10, 99.9 - i / 10, 1000) for i in range(30)] + [(i, 97, 97, 1000) for i in range(30, 45)] + [(45, 97, 99.5, 3000)]]
                return {"bars": out}

        def broker(path):
            if "calendar" in path:
                q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(path).query).items()}
                return [{"date": d, "close": "16:00"} for d in days if q["start"] <= d <= q["end"]]
            return [{"symbol": "AAA", "exchange": "NYSE", "name": "Triple A Inc", "status": "active"}]
        r = C.run(Fake(), broker, days[0], days[-1], log=lambda *a, **k: None, busy=lambda: False)
        self.assertEqual([(x["day"], x["symbol"], x["minute"], x["kept"]) for x in r["signals"]], [(days[-2], "AAA", 45, True)])
        self.assertAlmostEqual(r["signals"][0]["spread_bps"], 20.22, places=2)
        self.assertEqual(r["sessions"], len(days) - V.LOOKBACK)
        self.assertIn("1 signals", C.summary(C.joined([r], days[0], days[-1])))
        self.assertNotIn("INCOMPLETE", C.summary(C.joined([r], days[0], days[-1])))
        self.assertIn("INCOMPLETE: not read: 2025", C.summary(C.joined([r], days[0], "2025-02-01")))
        quiet = {"log": lambda *a, **k: None}
        self.assertEqual(C.run(Fake(), broker, days[0], days[-1], busy=lambda: False, first=days[-1], **quiet)["signals"], [])
        # the market opens after any number of steps: the study stops at once, whatever the phase
        for n in range(3):
            left, c = [n], Fake()

            def busy():
                left[0] -= 1
                return left[0] < 0
            with self.assertRaises(C.MarketHours):
                C.run(c, broker, days[0], days[-1], busy=busy, **quiet)
        gone = Fake()
        asked = []
        get = gone.get
        gone.get = lambda url: (asked.append(url), get(url))[1]
        C.run(gone, broker, days[0], days[-1], busy=lambda: False, known="2026-12-21", **quiet)
        self.assertTrue(any("corporate-actions" in u and "2026-12-21" in u for u in asked))

    def test_years_count_every_day_once_with_room_for_the_averages(self):
        y = C.years("2020-07-27", "2026-12-21")
        self.assertEqual(y[0], ("2020-07-27", "2020-07-27", "2020-12-31"))
        self.assertEqual((y[1], y[-1]), (("2020-11-15", "2021-01-01", "2021-12-31"), ("2025-11-15", "2026-01-01", "2026-12-21")))

    def test_it_cannot_reach_an_outcome(self):
        src = inspect.getsource(C)
        for word in ("simulate", "settle", "pnl", "take(", "next_day"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
