"""ChatGPT's research review batch R-REV-07 and 08 (2026-12-23). Written before the fix."""
import json
import os
import unittest
import urllib.parse

from trading import inplay_data as D
from trading import vwap_count as C
from trading import vwap_reclaim as V

DAYS = [f"2024-03-{d:02d}" for d in (*range(4, 9), *range(11, 16), *range(18, 23), *range(25, 29))] + ["2024-04-01", "2024-04-02", "2024-04-03"]
DAY, SENT = DAYS[-2], 46 * 60 + V.SEND_AFTER                     # the signal is the minute that starts at 45
CLOSE = 99.5


def market(after, wide=None, one_sided=False, feeds=("iex", "sip")):
    """One stock with one signal. ``after``: the price of everything later than the sending."""
    class Fake:
        requests = 0

        def get(self, url):
            self.requests += 1
            u = urllib.parse.urlparse(url)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            d = q.get("start", "")[:10]
            if "corporate-actions" in url:
                return {"corporate_actions": {}}
            if u.path.endswith("/quotes"):
                rows = [(t, 99.49, 99.51) for t in range(int(SENT) - 50, int(SENT) + 1, 5)] + [(SENT + x, after, after + 1) for x in (.001, .5, .999, 1.0, 5)]
                if wide and q["feed"] in feeds:
                    rows[10] = (SENT - .001, 99.49, 99.49 + wide)
                if one_sided:
                    rows[10] = (SENT - .001, 99.49, 0)
                a, b = D.seconds(d, [q["start"]])[0], D.seconds(d, [q["end"]])[0]
                return {"quotes": {"AAA": [{"t": D.rfc(d, t), "bp": x, "ap": y, "bs": 1, "as": 1} for t, x, y in rows if a <= t <= b]}}
            if q["timeframe"] == "1Day":
                return {"bars": {"AAA": [{"t": f"{x}T04:00:00Z", "o": 100, "h": 101, "l": 99, "c": 100, "v": 1e6} for x in DAYS if q["start"] <= x <= q["end"]]}}
            if q["timeframe"] == "30Min":
                return {"bars": {"AAA": [{"t": f"{x}T13:30:00Z", "o": 100, "h": 100, "l": 97, "c": 97 if x == DAY else 100, "v": 30_000 if x == DAY else 9_000}
                                         for x in DAYS if q["start"] <= D.rfc(x, 0) <= q["end"]]}}
            rows = [(i, 100 - i / 10, 99.9 - i / 10, 1000) for i in range(30)] + [(i, 97, 97, 1000) for i in range(30, 45)] + [(45, 97, CLOSE, 3000)] + [(i, after, after, 9000) for i in range(46, 120)]
            return {"bars": {"AAA": [{"t": D.rfc(d, 60 * m), "o": p, "h": max(p, c), "l": min(p, c), "c": c, "v": v, "vw": c} for m, p, c, v in rows]}}
    return Fake()


def broker(path):
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(path).query).items()}
    if "calendar" in path:
        return [{"date": d, "close": "16:00"} for d in DAYS if q["start"] <= d <= q["end"]]
    return [{"symbol": "AAA", "exchange": "NYSE", "name": "Triple A Inc", "status": "active"}]


def count(**k):
    r = C.run(market(**k), broker, DAYS[0], DAYS[-1], log=lambda *a, **k: None, busy=lambda: False)
    return [x for x in r["signals"] if x["day"] == DAY]


class Reviewer(unittest.TestCase):
    def test_r_rev_07_nothing_after_the_signal_changes_the_count(self):
        a, b = count(after=50.0), count(after=90.0)
        self.assertEqual(len(a), 1)
        self.assertEqual(a, b)                                  # signal, choice and the spread it is judged by

    def test_r_rev_08_the_spread_rule_is_fixed_and_applied_before_the_order(self):
        with open(os.path.join(os.path.dirname(V.__file__), "prereg", "vwap-reclaim.draft.json"), encoding="utf-8") as f:
            d = json.load(f)
        self.assertEqual(d["constants"].get("MAX_SPREAD"), .20)
        self.assertEqual(d["constants"], {k: getattr(V, k) for k in d["constants"]})
        ok = count(after=50.0)[0]
        self.assertTrue(ok["kept"])
        limit = V.MAX_SPREAD * ok["stop_distance_pct"] / 100 * CLOSE
        self.assertTrue(count(after=50.0, wide=round(limit - .02, 2))[0]["kept"])
        self.assertFalse(count(after=50.0, wide=round(limit + .02, 2))[0]["kept"])
        far = round(limit + .02, 2)                             # only what the live bot can see decides
        self.assertFalse(count(after=50.0, wide=far, feeds=("iex",))[0]["kept"])
        self.assertTrue(count(after=50.0, wide=far, feeds=("sip",))[0]["kept"])
        self.assertFalse(count(after=50.0, one_sided=True)[0]["kept"])      # an unknown spread is not a small one


if __name__ == "__main__":
    unittest.main()
