"""The two measurements before the lock, on invented data."""
import inspect
import unittest

import numpy as np

from trading import inplay as I
from trading import inplay_checks as C
from tests.trading.test_inplay_run import DAYS, Market, broker


class Coverage(unittest.TestCase):
    def file(self, day, rows):
        return "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n" + "".join(f"{day.replace('-', '')}|{s}|1|0|{v}|B,Q,N\n" for s, v in rows) + f"{len(rows)}\n"

    def test_a_missing_company_is_named_and_a_fund_is_not(self):
        got = C.cover("2024-01-02", {"AAA": 3e5, "BBB": 3e5, "CCC": 1e5, "FFF": 9e6, "NEW": 4e5, "BRK/B": 5e5}, {"AAA"}, {"AAA": "A Inc", "BBB": "B Inc", "FFF": "Some ETF"})
        self.assertEqual((got["wanted"], got["covered"], got["missing"], got["funds"], got["other_classes"]), (3, 1, ["BBB", "NEW"], 1, ["BRK/B"]))

    def test_a_wrong_or_short_file_is_not_a_day(self):
        d = "2024-01-02"
        rows = [(f"X{i}", 10) for i in range(5000)]
        self.assertEqual(len(C.finra(d, lambda u: self.file(d, rows))), 5000)
        for text in ("<html>", self.file(d, rows[:10]), self.file("2024-01-03", rows)):
            with self.assertRaises(I.MissingData):
                C.finra(d, lambda u, t=text: t)

    def test_one_unread_day_fails_the_check(self):
        names = [f"A{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(80)]
        rows = [(s, 3e5) for s in names] + [(f"x{i}", 1) for i in range(5000)]

        def get(url, bad=()):
            d = f"{url[-12:-8]}-{url[-8:-6]}-{url[-6:-4]}"
            if d in bad:
                raise OSError("404")
            return self.file(d, rows)
        run = lambda g: C.coverage(Market(), broker, DAYS[0], DAYS[5], log=lambda *a, **k: None, busy=lambda: False, get=g)  # noqa: E731
        r = run(get)
        self.assertEqual((r["passes"], r["ticker_days"], r["sessions"]), (True, 1.0, 6))
        r = run(lambda u: get(u, (DAYS[2],)))
        self.assertEqual((r["passes"], [x["day"] for x in r["unread"]]), (False, [DAYS[2]]))


class QuoteAge(unittest.TestCase):
    def test_an_older_limit_accepts_more_and_no_price_is_kept(self):
        t = np.arange(0.0, 23400.0, 20.0)
        qt = np.arange(0.0, 23400.0, 40.0)
        one = np.ones(len(qt))
        k = I.Tape(t, np.where(t < 390, 10.0, 10.2), np.full(len(t), 100.0), qt, 10.19 * one, 10.2 * one, 1e5 * one, 1e5 * one)
        o = I.Order("A", 305.0, 10.1, 10.3, 2.0, 100, ())
        r = C.ages(o, k, I.CLOSE)
        self.assertEqual((r["5"], r["30"]["wait_s"], r["age_at_arrival"]), ({"shares": 100, "wait_s": 1.0}, 1.0, 1.0))
        k = I.Tape(t, np.where(t < 410, 10.0, 10.2), np.full(len(t), 100.0), qt, 10.19 * one, 10.2 * one, 1e5 * one, 1e5 * one)
        r = C.ages(o, k, I.CLOSE)                               # triggered at 420, the quote is of 400
        self.assertEqual((r["5"]["wait_s"], r["30"]["wait_s"], r["age_at_arrival"]), (20.0, 1.0, 21.0))
        self.assertIsNone(C.ages(I.Order("A", 305.0, 99.0, 99.5, 2.0, 100, ()), k, I.CLOSE))

    def test_it_cannot_reach_an_outcome(self):
        src = inspect.getsource(C)
        for word in ("simulate", "settle", "pnl", "next_day", "take(-1", ".play("):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
