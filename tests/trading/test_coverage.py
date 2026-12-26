"""The count of what the replay of decisions can judge (trading/coverage.py). Synthetic bars and a made-up source only."""
import io
import json
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, time, timedelta, timezone

from trading import coverage
from trading.alpaca_data import NY
from trading.data import trading_days
from trading.guard import LiveTradingBlocked
from trading.hours import close_time
from trading.models import Bar

DAY = date(2023, 3, 15)


def bars(first, last, without=(), odd=None):
    out = []
    for d in trading_days(first, last):
        t, end, i = coverage.at(d, 0), datetime.combine(d, close_time(d)), 0
        while t < end:
            c = 100 + (i % 7) / 100
            if t not in without:
                out.append((odd or {}).get(t) or Bar("QQQ", t, c, c + .01, c - .01, c, 10.))
            t, i = t + timedelta(minutes=1), i + 1
    return out


def window(day=DAY, **kw):
    return bars(day - timedelta(days=coverage.WARMUP), day, **kw)


def m(d, hh, mm):
    return datetime.combine(d, time(hh, mm))


class Session(unittest.TestCase):
    def states(self, r):
        return {(w, t[11:16]): s for w, s, t in r["minutes"] if s != "ok"}

    def test_a_whole_history_can_be_judged_for_every_bot(self):
        r = coverage.session(DAY, window())
        self.assertEqual((r["own"], r["flat"], r["long"], r["short"], r["half"], r["bars"], r["undetermined"]), (True, True, True, True, False, 390, 0))
        self.assertEqual([w for w, _, _ in r["minutes"]].count("bell"), 12)
        self.assertEqual(self.states(r), {})

    def test_a_missing_bell_loses_the_day_and_the_days_after_it(self):
        gap = {m(DAY, 10, 29)}
        r = coverage.session(DAY, window(without=gap))
        self.assertEqual(self.states(r)[("bell", "10:29")], "missing")
        self.assertEqual((r["own"], r["flat"]), (False, False))
        later = trading_days(DAY, DAY + timedelta(days=40))
        for i in (1, 7, 14, 15):
            d = later[i]
            r = coverage.session(d, window(d, without=gap))
            self.assertEqual((r["own"], r["flat"]), (True, i > 14), i)

    def test_a_gap_between_the_bells_only_matters_to_a_bot_that_holds(self):
        r = coverage.session(DAY, window(without={m(DAY, 10, 10)}))
        self.assertEqual((r["own"], r["flat"], r["bars"]), (True, True, 389))
        self.assertFalse(r["long"] and r["short"])

    def test_dropped_and_undetermined_are_told_apart(self):
        spike = {m(DAY, 10, 29): Bar("QQQ", m(DAY, 10, 29), 100, 120, 100, 100, 10.)}
        r = coverage.session(DAY, window(odd=spike))
        self.assertEqual(self.states(r), {("bell", "10:29"): "dropped: extreme_wick"})
        self.assertFalse(r["flat"])
        near = {m(DAY, 10, 29): Bar("QQQ", m(DAY, 10, 29), 100, 104.9, 100, 100, 10.)}
        r = coverage.session(DAY, window(odd=near, without={m(DAY, 10, 28)}))
        self.assertEqual(self.states(r), {("bell", "10:29"): "undetermined"})
        self.assertFalse(r["flat"])

    def test_a_session_without_a_bar_is_missing_and_a_half_day_has_fewer_checks(self):
        r = coverage.session(DAY, bars(DAY - timedelta(days=35), DAY - timedelta(days=1)))
        self.assertEqual((r["own"], r["flat"], r["long"], r["short"], r["bars"]), (False,) * 4 + (0,))
        self.assertEqual({s for _, s, _ in r["minutes"]}, {"missing"})
        half = date(2023, 11, 24)
        r = coverage.session(half, window(half))
        self.assertEqual((r["half"], r["flat"], r["bars"], len(r["minutes"])), (True, True, 210, 8))


class Source:
    """The two addresses, two bars pages a month. ``bad``: the month that fails. ``trades``: minutes with a trade."""

    def __init__(self, rows, bad="", trades=(), code=500):
        self.rows, self.bad, self.trades, self.code, self.urls = rows, bad, trades, code, []

    def __call__(self, url, headers):
        self.urls.append(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        assert q["feed"] == "iex" and q["symbols"] == "QQQ"
        if url.startswith(coverage.TRADES_URL):
            return {"trades": {"QQQ": [{"p": 1}]} if q["start"] in self.trades else {}, "next_page_token": None}
        if self.bad and q["start"].startswith(self.bad):
            raise urllib.error.HTTPError(url, self.code, "x", {}, io.BytesIO())
        got = [b for b in self.rows if q["start"] <= utc(b.ts) <= q["end"]]
        cut = len(got) // 2
        part, token = (got[cut:], None) if q.get("page_token") else (got[:cut], "second")
        return {"bars": {"QQQ": [{"t": utc(b.ts), "o": b.open, "h": b.high, "l": b.low, "c": b.close, "v": b.volume} for b in part]}, "next_page_token": token}


def utc(t):
    return t.replace(tzinfo=NY).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Measure(unittest.TestCase):
    FIRST, LAST = date(2023, 3, 13), date(2023, 4, 6)

    def go(self, source):
        return coverage.measure("PKx", "s", self.FIRST, self.LAST, source, wait=lambda s: None)

    def rows(self, **kw):
        return bars(self.FIRST - timedelta(days=40), self.LAST, **kw)

    def test_counts_causes_and_evidence(self):
        gap = [m(date(2023, 3, 20), 9, 30), m(date(2023, 3, 21), 11, 29)]
        got = self.go(Source(self.rows(without=set(gap)), trades=[utc(gap[1])]))
        n = len(trading_days(self.FIRST, self.LAST))
        d = got["full_days"]
        self.assertEqual((d["sessions"], d["read"], d["unread"], d["own"], d["minutes_without_a_bar"], d["sessions_without_a_gap"]), (n, n, 0, n - 2, 2, n - 2))
        self.assertEqual(d["minutes"]["open"], {"missing": 1, "ok": n - 1})
        self.assertEqual(d["minutes"]["bell"], {"missing": 1, "ok": 12 * n - 1})
        self.assertEqual(d["flat"], 5)                           # the five sessions before the first gap; every later one is within 14
        self.assertEqual(got["missing_needed_minutes"], {"no trade in the history": 1, "trades in the history": 1, "not asked": 0})
        self.assertEqual(got["flat_lost_by"], {"own and warm-up: missing": 1, "own: missing": 1, "warm-up: missing": n - 7})
        self.assertEqual(got["full_days_by_year"], {"2023": d})
        self.assertEqual(got["half_days"]["sessions"], 0)

    def test_an_unread_month_is_no_gap(self):
        got = self.go(Source(self.rows(), bad="2023-04"))
        d, april = got["full_days"], len(trading_days(date(2023, 4, 1), self.LAST))
        self.assertEqual((d["unread"], d["read"], d["flat"], d["minutes_without_a_bar"]), (april, d["sessions"] - april, d["read"], 0))
        self.assertEqual(got["read_errors"], {"HTTPError": 1})
        self.assertEqual(got["missing_needed_minutes"], {"not asked": 0})
        everything = self.go(Source([b for b in self.rows() if b.ts.month != 3]))["full_days"]     # an empty answer for a month
        self.assertEqual((everything["read"], everything["unread"]), (0, everything["sessions"]))

    def test_the_result_holds_no_price_no_day_and_no_secret(self):
        got = self.go(Source(self.rows(without={m(date(2023, 3, 20), 9, 30)})))
        text = json.dumps({k: v for k, v in got.items() if k not in ("sample", "note")})
        self.assertNotRegex(text, r"\d{4}-\d\d-\d\d|100\.|PKx")

    def test_a_refusal_is_asked_again_and_another_error_is_not(self):
        for code, asked in ((500, 5), (429, 5), (403, 1)):
            s = Source(self.rows(), bad="2023-04", code=code)
            _, unread, errors = coverage.read("PKx", "s", self.FIRST, self.LAST, coverage.patiently(s, lambda x: None))
            self.assertEqual((min(unread), max(unread), errors), (date(2023, 4, 1), self.LAST, ["HTTPError"]))
            self.assertEqual(sum("start=2023-04" in u for u in s.urls), asked, code)

    def test_trades_need_every_page_the_field_and_a_paper_key(self):
        pages = [{"trades": {}, "next_page_token": "a"}, {"trades": {"QQQ": [{}]}, "next_page_token": None}]
        self.assertTrue(coverage.traded(m(DAY, 10, 0), "PKx", "s", lambda u, h: pages.pop(0)))
        with self.assertRaises(RuntimeError):
            coverage.traded(m(DAY, 10, 0), "PKx", "s", lambda u, h: {})
        with self.assertRaises(LiveTradingBlocked):
            coverage.traded(m(DAY, 10, 0), "AKx", "s", lambda u, h: {"trades": {}})
        seen = []
        coverage.traded(m(DAY, 10, 0), "PKx", "s", lambda u, h: seen.append(urllib.parse.unquote(u)) or {"trades": {}})
        self.assertIn("start=2023-03-15T14:00:00Z&end=2023-03-15T14:00:59.999999999Z", seen[0])


if __name__ == "__main__":
    unittest.main()
