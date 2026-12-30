"""The quantity told to the strategy against the broker's fills (trading/asof.py). Made-up fills only: no broker, no record."""
import itertools
import json
import random
import unittest
from dataclasses import replace
from datetime import datetime, timedelta

from trading.asof import EPS, SKEW, Decision, Fill, Read, Scope, judge

T = datetime(2026, 12, 28, 15, 0, 0)


def at(s):
    return T + timedelta(seconds=s)


def asked(told, decided=4.0, run="a", **kw):
    return Decision(**{"id": "d1", "symbol": "SPY", "account": "paper-1", "run": run, "at": at(decided), "told": told, **kw})


def read(began, ended, filled, run="a", fallback=False, **kw):
    return Read(**{"decision": "d1", "account": "paper-1", "run": run, "began": at(began), "ended": at(ended), "filled": filled, "symbol": "SPY",
                   "fallback": fallback, **kw})


def fills(*rows):
    return [Fill(f"f{i}", order, at(s), q, "SPY", "paper-1") for i, (order, s, q) in enumerate(rows)]


def final(fs):
    out = {}
    for f in fs:
        out[f.order] = out.get(f.order, 0.0) + f.qty
    return out


def scope(done, start=0.0, **kw):
    """A whole hour around everything, with the position that our own fills lead to."""
    return Scope(**{"symbol": "SPY", "account": "paper-1", "began": at(-1800), "ended": at(1800), "start": start, "end": start + sum(done.values()), "whole": True, "foreign": 0, **kw})


class Asof(unittest.TestCase):
    def says(self, verdict, why, told, fs, filled, decided=4.0, moments=(0, 3), by="a", fallback=False, end=None, sym="SPY", **kw):
        ref = read(*moments, filled, by, fallback, symbol=sym)
        end = final(fs) if end is None else end
        got = judge(asked(told, decided), ref, fs, end, scope(end, **kw))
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

    def test_a_negative_difference_of_the_clocks_is_refused(self):
        """ChatGPT, 20261226T124710Z: 5 bought half a second before the decision; -1 s left that fill out and "proved" 0."""
        fs = fills(("e", 3.5, 5))
        ask = lambda skew: judge(asked(0), read(0, 1, {}), fs, {"e": 5}, scope({"e": 5}), timedelta(seconds=skew))  # noqa: E731
        self.assertEqual(ask(1)[0], "unproven")
        self.assertEqual(ask(0)[0], "differs")                                                         # clocks said to be equal: allowed
        for bad in (-1, -1e-6):
            self.assertRaises(ValueError, ask, bad)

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
        self.assertEqual(judge(asked(5), None, fs, final(fs), scope(final(fs)))[0], "unproven")

    def test_a_fallback_that_is_not_said(self):
        """ChatGPT, 20261226T144927Z: null in the record was "proven" like False."""
        row = json.loads('{"decision": "d1", "account": "paper-1", "run": "a", "filled": {}, "symbol": "SPY", "fallback": null}')
        when = {"began": at(0), "ended": at(3)}
        for said, verdict in ((False, "proven"), (None, "unproven"), (True, "unproven"), (0, "unproven"), ("", "unproven"), ("false", "unproven")):
            with self.subTest(said):
                self.assertEqual(judge(asked(0), Read(**{**row, **when, "fallback": said}), [], {}, scope({}))[0], verdict)
        self.assertEqual(judge(asked(0), Read(**row, **when), [], {}, scope({}))[0], "unproven")
        del row["fallback"]
        self.assertRaises(TypeError, lambda: Read(**row, **when))                                      # a row without the field is no Read at all

    def test_moments_that_cannot_be(self):
        fs = fills(("e", -60, 5))
        self.says("unproven", "does not end before", 5, fs, {"e": 5}, moments=(0, 4.1))
        self.says("unproven", "does not end before", 5, fs, {"e": 5}, moments=(3, 2))
        self.says("proven", "", 5, fs, {"e": 5}, moments=(0, 4))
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
            self.says("unproven", "none", 5, fs + [Fill("z", "x", T, bad, "SPY", "paper-1")], {"e": 5}, end=end)

    def test_the_position_at_the_start(self):
        """ChatGPT, 20261226T115618Z: fills that add up do not show what was held before them."""
        fs = fills(("e", -60, 5))
        self.says("proven", "", 7, fs, {"e": 5}, start=2)
        self.says("differs", "another quantity", 5, fs, {"e": 5}, start=2)
        self.says("proven", "", 2, [], {}, start=2)
        self.says("proven", "", -2, [], {}, start=-2)
        for kw in ({"start": 0.0, "end": None}, {"start": None, "end": 5.0}):
            got = judge(asked(5), read(0, 3, {"e": 5}), fs, {"e": 5}, Scope("SPY", "paper-1", at(-1800), at(1800), whole=True, foreign=0, **kw))
            self.assertEqual(got, ("unproven", "no position to start from, or none at the end"))
        got = judge(asked(5), read(0, 3, {"e": 5}), fs, {"e": 5}, None)
        self.assertEqual(got[0], "unproven")

    def test_somebody_else_moved_the_position(self):
        fs = fills(("e", -60, 5))
        got = judge(asked(5), read(0, 3, {"e": 5}), fs, {"e": 5}, scope({"e": 5}, end=0.0))
        self.assertEqual(got, ("unproven", "the position at the end is not what our fills make of the one at the start"))   # closed by hand
        self.says("unproven", "not ours", 5, fs, {"e": 5}, foreign=2)                                  # sold and bought back by hand: the end alone would not show it

    def test_a_listing_that_is_not_known_to_be_whole(self):
        fs = fills(("e", -60, 5))
        for whole in (False, None):
            self.says("unproven", "known to be whole", 5, fs, {"e": 5}, whole=whole)

    def test_another_symbol(self):
        fs = fills(("e", -60, 5))
        self.says("unproven", "another symbol", 5, fs, {"e": 5}, sym="QQQ")
        self.says("unproven", "another symbol", 5, fs, {"e": 5}, symbol="QQQ")
        self.says("unproven", "another symbol", 5, fs + [Fill("z", "x", at(-50), 1, "QQQ", "paper-1")], {"e": 5})

    def test_a_decision_on_another_symbol(self):
        """ChatGPT, 20261226T135549Z: a decision on QQQ was "proven" by a whole and empty listing of SPY from the same process."""
        for sym in ("QQQ", "", None):
            self.assertEqual(judge(asked(0, symbol=sym), read(0, 3, {}), [], {}, scope({})), ("unproven", "another symbol"))
        self.assertEqual(judge(asked(0, symbol=""), read(0, 3, {}, symbol=""), [], {}, scope({}, symbol="")), ("unproven", "another symbol"))
        self.assertEqual(judge(asked(0, symbol="QQQ"), read(0, 3, {}, symbol="QQQ"), [], {}, scope({}, symbol="QQQ"))[0], "proven")

    def test_the_reference_of_another_decision(self):
        fs = fills(("e", -60, 5))
        ask = lambda one, other: judge(asked(5, id=one), read(0, 3, {"e": 5}, decision=other), fs, {"e": 5}, scope({"e": 5}))  # noqa: E731
        self.assertEqual(ask("d2", "d2")[0], "proven")
        for one, other in (("d2", "d1"), ("d1", "d2"), ("d1", None), (None, None), ("", "")):
            self.assertEqual(ask(one, other), ("unproven", "the reference of another decision"))

    def test_another_account(self):
        fs = fills(("e", -60, 5))

        def ask(asks="paper-1", reads="paper-1", lists="paper-1", trades="paper-1"):
            return judge(asked(5, account=asks), read(0, 3, {"e": 5}, account=reads), [replace(f, account=trades) for f in fs], {"e": 5},
                         scope({"e": 5}, account=lists))
        self.assertEqual(ask()[0], "proven")
        for kw in ({"asks": "paper-2"}, {"reads": "paper-2"}, {"lists": "paper-2"}, {"trades": "paper-2"}, {"reads": None}, {"lists": None},
                   dict.fromkeys(("asks", "reads", "lists", "trades")), dict.fromkeys(("asks", "reads", "lists", "trades"), "")):
            with self.subTest(kw):
                self.assertEqual(ask(**kw), ("unproven", "another account"))

    def test_a_process_that_is_not_known(self):
        for run in (None, ""):
            self.assertEqual(judge(asked(0, run=run), read(0, 3, {}, run), [], {}, scope({})), ("unproven", "the book was read by another process"))

    def test_outside_the_scope(self):
        fs = fills(("e", -60, 5))
        self.says("unproven", "outside", 5, fs, {"e": 5}, began=at(-59))                                # it may be in the start already
        self.says("unproven", "outside", 5, fs, {"e": 5}, began=at(-61))                                # within the clocks' difference
        self.says("proven", "", 5, fs, {"e": 5}, began=at(-61.1))
        self.says("unproven", "outside", 0, [], {}, began=at(-1))                                       # read as early as that
        self.says("proven", "", 0, [], {}, began=at(-1.1))
        self.says("unproven", "outside", 5, fs, {"e": 5}, ended=at(5))                                  # a fill before the decision may be missing
        self.says("proven", "", 5, fs, {"e": 5}, ended=at(5.1))
        late = fills(("e", -60, 5), ("x", 60, -5))
        self.says("unproven", "outside", 5, late, {"e": 5}, ended=at(58.9))
        self.says("proven", "", 5, late, {"e": 5}, ended=at(59))

    def test_a_start_or_an_end_that_is_none(self):
        for bad in (float("nan"), float("inf")):
            for kw in ({"start": bad}, {"end": bad}):
                got = judge(asked(0), read(0, 3, {}), [], {}, scope({}, **kw))
                self.assertEqual(got, ("unproven", "a quantity that is none"))

    def test_small_quantities(self):
        for q in (1, .2):
            fs = fills(("e", -60, q))
            self.says("proven", "", q, fs, {"e": q})
            self.says("differs", "another quantity", 0, fs, {"e": q})
            self.says("unproven", "no step", 0, fs, {"e": q / 2})
        self.says("unproven", "side", 5, fills(("e", -60, 5), ("e", -50, 0)), {"e": 5})
        self.says("proven", "", 0, [], {}, moments=(3, 3))                                            # an answer in no time at all

    def test_against_a_simulated_account(self):
        """Made-up days. The truth is known here: never "proven" when the account held another quantity at the decision, never
        "differs" when it held the told one from the answer on. The broker's clock is off by up to 0.9 s, unknown to the model."""
        rng, seen = random.Random(7), {}
        for _ in range(20_000):
            start = rng.choice((0, 0, 5, -3))
            off = rng.uniform(-.9, .9)
            true, n = [], itertools.count()
            for o in range(rng.randrange(4)):
                side = rng.choice((1, -1))
                for _ in range(rng.randrange(1, 4)):
                    true.append((f"o{o}", rng.choice((rng.uniform(-10, 10), rng.randrange(-3, 7))), side * rng.randrange(1, 4)))
            fs = [Fill(str(next(n)), o, at(s + off), q, "SPY", "paper-1") for o, s, q in true]
            snap = rng.uniform(0, 3)                                                                   # when the broker made its answer
            ref = {o: sum(q for p, s, q in true if p == o and s <= snap) for o, _, _ in true}
            then = start + sum(q for _, s, q in true if s <= snap)
            told = then if rng.random() < .8 else then + rng.choice((1, -1))
            now = start + sum(q for _, s, q in true if s <= 4)
            verdict, _ = judge(asked(told), read(0, 3, ref), fs, final(fs), scope(final(fs), start))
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
