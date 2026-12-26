"""The quantity told to the strategy against the broker's fills (trading/asof.py). Made-up fills only: no broker, no record."""
import itertools
import random
import unittest
from datetime import datetime, timedelta

from trading.asof import EPS, SKEW, Fill, Read, judge

T = datetime(2026, 12, 28, 15, 0, 0)


def at(s):
    return T + timedelta(seconds=s)


def fills(*rows):
    return [Fill(f"f{i}", order, at(s), q) for i, (order, s, q) in enumerate(rows)]


def final(fs):
    out = {}
    for f in fs:
        out[f.order] = out.get(f.order, 0.0) + f.qty
    return out


class Asof(unittest.TestCase):
    def says(self, verdict, why, told, fs, filled, decided=4.0, read=(0, 3), run="a", by="a", fallback=False, end=None):
        ref = Read(by, at(read[0]), at(read[1]), filled, fallback)
        got = judge(told, at(decided), run, ref, fs, final(fs) if end is None else end)
        self.assertEqual(got[0], verdict, got)
        self.assertIn(why, got[1])

    def test_nothing_changed(self):
        self.says("proven", "", 0, [], {})
        fs = fills(("e", -60, 5))
        self.says("proven", "", 5, fs, {"e": 5})
        self.says("proven", "", -5, fills(("e", -60, -5)), {"e": -5})
        self.says("proven", "", 0, fills(("e", -60, 5), ("x", -30, -5)), {"e": 5, "x": -5})
        self.says("proven", "", 5, fills(("e", -60, 5), ("x", 6, -5)), {"e": 5, "x": 0})                # sold after the decision

    def test_equal_at_a_moment_of_the_read_and_changed_before_the_decision(self):
        """ChatGPT, 20261226T095438Z: read 10:00:00 to 10:00:03, 5 bought at 10:00:01, decided at 10:00:04 on nothing held."""
        fs = fills(("e", 1, 5))
        for ref in ({}, {"e": 0}):
            self.says("differs", "before the decision", 0, fs, ref)
        self.says("differs", "another quantity", 0, fs, {"e": 5})
        self.says("proven", "", 5, fs, {"e": 5})                                                       # the answer held it

    def test_a_fill_near_the_decision_decides_nothing(self):
        for s, verdict in ((2.9, "differs"), (3.0, "unproven"), (4.0, "unproven"), (5.0, "unproven"), (5.1, "proven")):
            with self.subTest(s):
                self.says(verdict, "", 0, fills(("e", s, 5)), {})

    def test_a_change_that_came_back(self):
        self.says("unproven", "between", 0, fills(("e", 1, 5), ("x", 2, -5)), {})

    def test_a_partial_fill(self):
        fs = fills(("e", -9, 2), ("e", -5, 1), ("e", 1.5, 2))
        self.says("differs", "before the decision", 3, fs, {"e": 3})
        self.says("differs", "another quantity", 5, fs, {"e": 3})
        self.says("proven", "", 5, fs, {"e": 5})
        self.says("unproven", "no step", 4, fs, {"e": 4})
        self.says("unproven", "no step", 6, fs, {"e": 6})
        late = fills(("e", -9, 2), ("e", 9, 3))
        self.says("proven", "", 2, late, {"e": 2})

    def test_one_instant_without_an_order(self):
        same = fills(("e", -9, 2), ("e", -9, 3), ("e", -5, 1))
        self.says("unproven", "no step", 2, same, {"e": 2})                                            # which of the two is not said
        self.says("proven", "", 5, fills(("e", -9, 2), ("e", -9, 3)), {"e": 5})
        two = fills(("e", 1, 5), ("x", 1, -2))                                                       # two orders: the reference tells them apart
        self.says("differs", "before the decision", 5, two, {"e": 5, "x": 0})
        self.says("proven", "", 3, two, {"e": 5, "x": -2})

    def test_an_older_book_another_process_or_no_reference(self):
        fs = fills(("e", -60, 5))
        self.says("unproven", "older book", 5, fs, {"e": 5}, fallback=True)
        self.says("unproven", "another process", 5, fs, {"e": 5}, by="b")
        self.says("unproven", "no reference", 5, fs, None)
        self.assertEqual(judge(5, at(4), "a", None, fs, final(fs))[0], "unproven")

    def test_moments_that_cannot_be(self):
        fs = fills(("e", -60, 5))
        self.says("unproven", "does not end before", 5, fs, {"e": 5}, read=(0, 4.1))
        self.says("unproven", "does not end before", 5, fs, {"e": 5}, read=(3, 2))
        self.says("proven", "", 5, fs, {"e": 5}, read=(0, 4))
        self.says("proven", "", 5, fills(("e", 4, 5)), {"e": 5}, decided=9)                          # within the clocks' difference
        self.says("unproven", "from after it", 5, fills(("e", 4.1, 5)), {"e": 5}, decided=9)

    def test_fills_that_are_not_whole(self):
        fs = fills(("e", -60, 5), ("x", 60, -5))
        end = final(fs)
        self.says("unproven", "not whole", 5, fs[:1], {"e": 5}, end=end)
        self.says("unproven", "not whole", 5, fs, {"e": 5, "y": 0}, end=end)
        self.says("unproven", "unknown order", 5, fs, {"e": 5}, end={"e": 5})
        self.says("unproven", "twice", 5, fs + fs[:1], {"e": 5}, end=end)
        self.says("unproven", "side", 5, fills(("e", -60, 6), ("e", -50, -1)), {"e": 5})
        for bad in (float("nan"), float("inf")):
            self.says("unproven", "none", bad, fs, {"e": 5}, end=end)
            self.says("unproven", "none", 5, fs, {"e": bad}, end=end)
            self.says("unproven", "none", 5, fs, {"e": 5}, end={**end, "x": bad})
            self.says("unproven", "none", 5, fs + [Fill("z", "x", T, bad)], {"e": 5}, end=end)

    def test_against_a_simulated_account(self):
        """Made-up days. The truth is known here: never "proven" when the account held another quantity at the decision, never
        "differs" when it held the told one from the answer on. The broker's clock is off by up to 0.9 s, unknown to the model."""
        rng, seen = random.Random(7), {}
        for _ in range(20_000):
            off = rng.uniform(-.9, .9)
            true, n = [], itertools.count()
            for o in range(rng.randrange(4)):
                side = rng.choice((1, -1))
                for _ in range(rng.randrange(1, 4)):
                    true.append((f"o{o}", rng.choice((rng.uniform(-10, 10), rng.randrange(-3, 7))), side * rng.randrange(1, 4)))
            fs = [Fill(str(next(n)), o, at(s + off), q) for o, s, q in true]
            snap = rng.uniform(0, 3)                                                                   # when the broker made its answer
            ref = {o: sum(q for p, s, q in true if p == o and s <= snap) for o, _, _ in true}
            then = sum(q for _, s, q in true if s <= snap)
            told = then if rng.random() < .8 else then + rng.choice((1, -1))
            now = sum(q for _, s, q in true if s <= 4)
            verdict, _ = judge(told, at(4), "a", Read("a", at(0), at(3), ref), fs, final(fs))
            seen[verdict] = seen.get(verdict, 0) + 1
            if verdict == "proven":
                self.assertLess(abs(told - now), EPS)
            if verdict == "differs":
                self.assertTrue(told != then or told != now)
        self.assertEqual(set(seen), {"proven", "differs", "unproven"})
        self.assertGreater(min(seen.values()), 500, seen)
        self.assertEqual(SKEW, timedelta(seconds=1))


if __name__ == "__main__":
    unittest.main()
