"""A fixed part of the storm (tests/trading/storm.py) on every push."""
import json
import os
import unittest
from datetime import timedelta
from types import SimpleNamespace

from tests.trading.storm import blame, flaws
from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_paper import hold, utc
from trading import exposure


class Storm(unittest.TestCase):
    def test_exit_delay_only_excuses_the_time_explained_by_the_broker(self):
        start = utc(10, 0)
        scenarios = (
            # Configured fill delay, total time without a stop, time to send, expected cause.
            (25, 20, 2, "slow fill"),
            (25, 20, 5, "slow fill"),
            (25, 20, 8, "our own time"),
            (25, 20, None, "our own time"),
            (3, 20, 2, "our own time"),
            (3, 120, 2, "our own time"),
            (25, 120, 2, "our own time"),
            (12, 20, 4, "our own time"),
            (3, 8, 4, "slow fill"),
        )
        for delay, duration, seconds, expected in scenarios:
            with self.subTest(delay=delay, duration=duration, seconds=seconds):
                end = start + timedelta(seconds=duration)
                report = {"positions": [{"start": start, "end": end, "entry_no_stop_s": 0,
                                         "exit_no_stop_s": duration, "other_no_stop_s": 0}]}
                log = [] if seconds is None else [("exit", start + timedelta(seconds=seconds))]
                broker = SimpleNamespace(log=log, failed=[], deaths=[], faults={"exit_delay": delay})
                self.assertEqual([row["why"] for row in blame(broker, report)], [expected])

    def test_many_faults_at_once(self):
        """256 and 833 once left a position of three shares under a stop of 33: the look after a
        partial entry had failed and was repeated a minute later. The stop then turned the position."""
        for seed in (256, 833, *range(60)):
            with self.subTest(seed):
                self.assertEqual(flaws(seed)[0], [])

    def test_the_runner_and_the_closer_in_the_same_storm(self):
        entries = 0
        for seed in range(24):
            with self.subTest(seed):
                out, _, b, _ = flaws(seed, closer=True)
                self.assertEqual(out, [])
                entries += b.facts["entries"]
        self.assertGreaterEqual(entries, 24)                    # without a trade it proves nothing

    def test_the_exit_that_moves_the_stop_in_the_same_storm(self):
        """Isolated mode. 3 is the session that showed an hour of protection as an hour without."""
        entries = 0
        for seed in range(16):
            with self.subTest(seed):
                out, _, b, _ = flaws(seed, closer=True, mode="stop")
                self.assertEqual(out, [])
                entries += b.facts["entries"]
        self.assertGreaterEqual(entries, 16)

    def test_every_seed_that_once_left_a_part_bare(self):
        """The 25 seeds of ``storm_entry_seeds.json``. With their faults: no reversal, nothing left, and what took
        longer is red. Without the faults: no entry is bare for more than five seconds, at the live speed
        and at the slow one at which they were found. A fault at that very moment can still make it longer:
        no client can place a stop with a broker that does not answer."""
        with open(os.path.join(os.path.dirname(__file__), "storm_entry_seeds.json"), encoding="utf-8") as f:
            seeds = [r["seed"] for r in json.load(f)["rows"]]
        self.assertEqual(len(seeds), 25)
        entries = 0
        for seed in seeds:
            for speed, calm in ((1.0, False), (0.35, False), (1.0, True), (0.35, True)):
                with self.subTest(seed=seed, speed=speed, calm=calm):
                    out, _, b, _ = flaws(seed, closer=True, speed=speed, calm_=calm)
                    self.assertEqual(out, [])
                    entries += b.facts["entries"] if calm and speed < 1 else 0
        self.assertGreaterEqual(entries, 25)                    # the days do contain trades

    def test_the_storms_contain_trades(self):
        """A session without an entry proves nothing."""
        self.assertGreaterEqual(sum(flaws(seed)[2].facts["entries"] for seed in range(12)), 12)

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

    def test_a_broker_that_answers_wrongly_all_the_time(self):
        """Seed 11, 40 % of all answers useless: 12 to 15 s until 2026-12-25, because such an answer was neither asked for
        again nor counted against an entry. Every setting that trades stays under five seconds."""
        for kw in ({"mode": "stop", "hard": True}, {"mode": "stop", "near": True}, {"mode": "stop"}, {"mode": "cancel"}, {"mode": "cancel", "bold": True}):
            with self.subTest(**kw):
                out, _, b, status = flaws(11, closer=True, **kw)
                self.assertEqual((out, status), ([], "ok"))
                self.assertGreater(b.facts["entries"], 0)
                self.assertLess(max(b.facts[k] for k in ("entry", "exit", "other")), 5)

    def test_the_runner_dies_between_the_cancel_and_the_sale(self):
        """Seed 266, a slow broker: 6.9 s, because the closer began to count when it looked. The broker knows when the stop went."""
        out, runs, b, status = flaws(266, closer=True, mode="cancel", speed=1, bold=True)
        self.assertEqual((out, status), ([], "ok"))
        self.assertIn("exit_finished_by_closer", [e["kind"] for e in runs[-1].events])
        self.assertLess(b.facts["exit"], 5)

    def test_the_runner_dies_beside_a_nearly_perfect_broker(self):
        """Seeds never used before 2026-12-25: with the closer of #148 the entry was bare for 55.4 and 54.0 s."""
        for seed in (340, 581):
            with self.subTest(seed=seed):
                out, _, b, _ = flaws(seed, closer=True, mode="cancel")
                self.assertEqual(out, [])
                self.assertGreater(b.facts["entries"], 0)
                self.assertLess(b.facts["entry"], 5)

    def test_a_broker_that_loses_too_many_answers_gets_no_entry(self):
        """Seed 509, 15 % of all requests fail: 9.6 s once. Entries are refused all day; those that a quiet minute lets
        through (which ones depends on the order of the requests) are protected in time."""
        out, runs, b, status = flaws(509, closer=True, mode="cancel")
        self.assertEqual((out, status), ([], "ok"))
        self.assertLess(b.facts["entry"], exposure.LIMIT_S)
        self.assertGreaterEqual(sum(e["kind"] == "reject" and e["reason"] == "broker_slow" for r in runs for e in r.events), 5)      # that each such look refuses is asked in test_28 and test_ready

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
