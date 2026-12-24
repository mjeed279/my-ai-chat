"""A fixed part of the storm (tests/trading/storm.py) on every push."""
import unittest

from tests.trading.storm import flaws
from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_paper import hold


class Storm(unittest.TestCase):
    def test_many_faults_at_once(self):
        """256 and 833 once left a position of three shares under a stop of 33: the look after a
        partial entry had failed and was repeated a minute later. The stop then turned the position."""
        for seed in (256, 833, *range(60)):
            with self.subTest(seed):
                self.assertEqual(flaws(seed)[0], [])

    def test_the_runner_and_the_closer_in_the_same_storm(self):
        for seed in range(24):
            with self.subTest(seed):
                self.assertEqual(flaws(seed, closer=True)[0], [])

    def test_the_exit_that_moves_the_stop_in_the_same_storm(self):
        """Isolated mode. 3 is the session that showed an hour of protection as an hour without."""
        for seed in range(16):
            with self.subTest(seed):
                self.assertEqual(flaws(seed, closer=True, mode="stop")[0], [])

    def longest(self, seed, part, **kw):
        out, _, b, _ = flaws(seed, closer=True, mode="stop", **kw)
        self.assertEqual(out, [])
        return b.facts[part]

    def test_sessions_that_were_over_the_limit_stay_under_it(self):
        """One seed for each cause that could be removed (coordination/results/entry-exit-causes.md). Those whose
        cause is the broken connection itself are listed there and are still over."""
        for seed in (11, 13, 14, 18, 26, 290, 322):
            with self.subTest(entry=seed):
                self.assertLess(self.longest(seed, "entry", hard=True), 5)
        for seed in (0, 20, 165, 266):
            with self.subTest(exit=seed):
                self.assertEqual((self.longest(seed, "exit", near=True), self.longest(seed, "other", near=True)), (0.0, 0.0))

    def test_a_failed_look_after_an_entry_is_repeated_in_seconds(self):
        looks, sent = [], []

        def plan(i, method, path, at):
            if method == "POST":
                sent.append(at)
            if "/positions/" in path and sent:
                looks.append(at)
                return (FAULTS["503"], "before") if len(looks) <= 6 else None
        r, b, _, _ = session(plan, path=hold, partial=3)
        r.run(max_minutes=8)
        gaps = [(y - x).total_seconds() for x, y in zip(looks, looks[1:7])]
        self.assertLessEqual(max(gaps), 6)
        self.assertEqual([o["qty"] for o in b._all() if o["type"] == "stop" and o["status"] == "new"], ["3"])


if __name__ == "__main__":
    unittest.main()
