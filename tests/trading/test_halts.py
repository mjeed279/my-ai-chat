"""The official halts: short ones, resumptions, and days nobody can vouch for."""
import json
import math
import os
import unittest
from unittest import mock

import numpy as np

from trading import halts as H
from trading import inplay as I
from trading import inplay_run as R

DAYS = ["2024-01-09", "2024-01-10", "2024-01-11", "2024-01-12"]


def item(s, day, a, end="", b="", reason="LUDP"):
    f = {"IssueSymbol": s, "HaltDate": day, "HaltTime": a, "IssueName": "x &amp; y", "Mkt": "Q", "ReasonCode": reason, "PauseThresholdPrice": "", "ResumptionDate": end, "ResumptionQuoteTime": b, "ResumptionTradeTime": b}
    return "<item><title>x</title>" + "".join(f"<ndaq:{k}>{v}</ndaq:{k}>" for k, v in f.items()) + "</item>"


def feed(*items):
    return '\ufeff<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel><title>t</title>' + "".join(items) + "</channel></rss>"


def build(pages):
    def get(url):
        x = pages[f"{url[-4:]}-{url[-8:-6]}-{url[-6:-4]}"]
        if isinstance(x, Exception):
            raise x
        return x
    return H.build(DAYS, get, sleep=lambda s: None, log=lambda *a, **k: None)


OTHER = feed(item("ZZZ", "01/09/2024", "10:00:00", "01/09/2024", "10:05:00"))


class Feed(unittest.TestCase):
    def test_times_reasons_and_halts_over_days(self):
        r = build({DAYS[0]: OTHER, DAYS[1]: feed(item("AAA", "01/10/2024", "09:31:26.125", "01/10/2024", "09:36:26"), item("AAA", "01/10/2024", "09:55:00", "01/10/2024", "09:56:30"),
                                                 item("NEWS", "01/10/2024", "15:59:00", "01/12/2024", "10:30:00", "T1"), item("GONE", "01/10/2024", "11:00:00", reason="T12")),
                   DAYS[2]: feed(item("BBB", "01/11/2024", "10:00:00", "01/11/2024", "10:05:00")), DAYS[3]: feed(item("BBB", "01/12/2024", "10:00:00", "01/12/2024", "10:05:00"))})
        h = H.Halts(json.loads(json.dumps(r)))
        self.assertEqual(h.of(DAYS[1], "AAA"), [(86.125, 386.0), (1500.0, 1590.0)])           # the second is far shorter than 290 s
        self.assertEqual((h.of(DAYS[1], "NEWS"), h.of(DAYS[2], "NEWS"), h.of(DAYS[3], "NEWS")), ([(23340.0, math.inf)], [(-34200.0, math.inf)], [(-34200.0, 3600.0)]))
        self.assertEqual(h.of(DAYS[1], "GONE"), [(5400.0, math.inf)])
        self.assertEqual(h.of(DAYS[1], "CLEAN"), [])

    def test_what_cannot_be_verified_is_unknown(self):
        """A list without halts is not a day without halts."""
        for bad in (feed(), "<html>", "", feed(item("A", "01/11/2024", "10:00:00")), feed(item("", "01/10/2024", "10:00:00")), feed(item("A", "01/10/2024", "")),
                    feed("<item><title>x</title></item>"), OTHER, OSError("503"), '<!DOCTYPE x [<!ENTITY a "b">]><rss/>'):
            r = build({DAYS[0]: OTHER, DAYS[1]: bad, DAYS[2]: OSError(), DAYS[3]: OSError()})
            h = H.Halts(r)
            self.assertEqual(h.of(DAYS[0], "A"), [])
            with self.subTest(str(bad)[-80:]), self.assertRaises(H.UnknownDay):
                h.of(DAYS[1], "A")
        with self.assertRaises(H.UnknownDay):
            H.Halts({"days": {}, "halts": {}}).of("2024-01-10", "A")

    def test_a_halt_without_an_end_goes_on_until_the_stock_trades(self):
        day = lambda i, *more: feed(item("ZZZ", f"01/{9 + i:02d}/2024", "10:00:00", f"01/{9 + i:02d}/2024", "10:05:00"), *more)  # noqa: E731
        r = build({DAYS[0]: day(0, item("CARA", "01/09/2024", "15:00:00", reason="D"), item("ODD", "01/09/2024", "11:00:00", "01/09/2024", "10:00:00")), DAYS[1]: day(1),
                   DAYS[2]: day(2, item("CARA", "01/11/2024", "12:00:00", "01/11/2024", "12:05:00")), DAYS[3]: day(3)})
        h = H.Halts(json.loads(json.dumps(r)))
        self.assertEqual(h.of(DAYS[0], "CARA"), [(19800.0, math.inf)])
        self.assertEqual(h.of(DAYS[1], "CARA"), [(H.START, H.START)])
        self.assertEqual(h.of(DAYS[2], "CARA"), [(H.START, H.START), (9000.0, 9300.0)])
        self.assertEqual(h.of(DAYS[3], "CARA"), [])             # its last halt ended
        self.assertEqual((h.of(DAYS[0], "ODD"), h.of(DAYS[1], "ODD")), ([(5400.0, math.inf)], [(H.START, H.START)]))      # an end before the start is no end
        quiet, late = np.array([]), np.array([700.0, 800.0])
        self.assertEqual((H.until_it_trades(h.of(DAYS[1], "CARA"), quiet), H.until_it_trades(h.of(DAYS[1], "CARA"), late)), ([(H.START, math.inf)], [(H.START, 700.0)]))

    def test_halts_from_before_the_period_and_across_parts(self):
        """The first part ends with a halt over the border and one without an end."""
        one = {"source": "s", "days": {DAYS[0]: 3}, "halts": {DAYS[0]: {"NEWS": [[23000.0, None, "T1"]], "CARA": [[19800.0, None, "D"]]}}}
        two = {"source": "s", "days": {DAYS[1]: 1, DAYS[2]: "UnknownDay"}, "halts": {DAYS[1]: {"X": [[1.0, 2.0, "LUDP"]]}}}
        again = {"source": "s", "days": {DAYS[2]: 2}, "halts": {DAYS[2]: {"Y": [[5.0, 9.0, "LUDP"]]}}}
        h = H.Halts(H.join([one, two, again]))
        self.assertEqual((h.of(DAYS[1], "NEWS"), h.of(DAYS[1], "CARA"), h.of(DAYS[1], "X"), h.of(DAYS[2], "Y")), ([(H.START, H.START)], [(H.START, H.START)], [(1.0, 2.0)], [(5.0, 9.0)]))
        h.whole(DAYS[:3])
        for bad in ([DAYS[0], DAYS[3]], ["2024-01-08", DAYS[0]]):
            with self.assertRaises(H.UnknownDay):
                h.whole(bad)
        with mock.patch.object(R, "HALTS", H.Halts({"days": {f"d{i:02}": 5 for i in range(1, 30)}, "halts": {}})):
            s = [f"d{i:02}" for i in range(30)]
            R.halts_known(s, "d21")
            with self.assertRaises(H.UnknownDay):
                R.halts_known(s, "d20")                          # d00, twenty sessions before, was never read
            with self.assertRaises(I.MissingData):
                R.halts_known(s, "d05")

    def test_never_two_requests_within_a_minute(self):
        now, asked, saved = [0.0], [], []

        def get(url):
            asked.append(now[0])
            return "<html>" if len(asked) in (2, 3) else OTHER
        H.build(DAYS, get, sleep=lambda s: now.__setitem__(0, now[0] + s), log=lambda *a, **k: None, save=saved.append)
        self.assertGreaterEqual(min(b - a for a, b in zip(asked, asked[1:])), 60)
        self.assertTrue(saved)

    def test_an_unknown_day_cannot_be_simulated(self):
        R.HALTS = None
        self.addCleanup(setattr, R, "HALTS", None)
        with open(os.path.join(R.PREREG, "halts.json"), encoding="utf-8") as f:
            days = json.load(f)["days"]
        for d in ("2015-01-05", *(d for d, n in days.items() if type(n) is not int)):
            with self.assertRaises(H.UnknownDay):
                R.official(d, "AAPL")


class Engine(unittest.TestCase):
    def setUp(self):                                            # invented prices; ``R.both`` asks for the lock
        p = mock.patch.object(R, "locked", lambda *a: {})
        p.start()
        self.addCleanup(p.stop)

    def run_(self, halts, resume_trades_at=400.0):
        """Quotes on every second; trades stop at 400 s and come back later."""
        q = np.arange(0.0, 23400.0)
        t = q[(q <= 400) | (q >= resume_trades_at)]
        one = np.ones(len(q))
        k = I.Tape(t, np.where(t < 400, 10.0, 10.2), np.full(len(t), 100.0), q, 10.19 * one, 10.2 * one, 1e5 * one, 1e5 * one)
        o = I.Order("A", 305.0, 10.1, 10.3, 2.0, 100, ())
        return R.both(o, k, lambda n, p: 0.0, I.CLOSE, None, halts)

    def test_a_short_halt_stops_the_entry_and_resuming_late_too(self):
        for r in self.run_([]):
            self.assertAlmostEqual(r.entry[0][0], 401, delta=1)
        for r in self.run_([(400.5, 460.0)], 520.0):            # 120 s without a trade: neither reading sees it alone
            self.assertGreaterEqual(r.entry[0][0], 520)              # scheduled for 460, the first trade is at 520

    def test_the_next_session_has_its_own_halts(self):
        q = np.arange(0.0, 23400.0)
        one = np.ones(len(q))
        k = R.tradable(I.Tape(q, 10.0 * one, one, q, 9.99 * one, 10.0 * one, one, one), [(0.0, 600.0)])
        self.assertEqual((k.qt[0], len(k.t)), (600.0, len(q)))
        self.assertGreaterEqual(I.take(-1, 1.0, I.CLOSE, 0 + 1, I.Tape(k.t, k.p, k.s, k.qt, k.bid, k.ask, 100 * k.bs, 100 * k.as_))[0][0], 600.0)

    def test_a_halt_to_the_end_of_the_day_never_fills(self):
        for r in self.run_([(400.0, math.inf)]):
            self.assertEqual((r.status, r.qty), ("not_filled", 0))


if __name__ == "__main__":
    unittest.main()
