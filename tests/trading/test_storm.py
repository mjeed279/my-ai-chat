"""A fixed part of the storm (tests/trading/storm.py) on every push."""
import unittest

from tests.trading.storm import flaws
from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_paper import hold, utc


class Storm(unittest.TestCase):
    def test_many_faults_at_once(self):
        """256 and 833 once left a position of three shares under a stop of 33: the look after a
        partial entry had failed and was repeated a minute later. The stop then turned the position."""
        for seed in (256, 833, *range(60)):
            with self.subTest(seed):
                self.assertEqual(flaws(seed)[0], [])

    def test_a_failed_look_after_an_entry_is_repeated_in_seconds(self):
        looks = []

        def plan(i, method, path, at):
            if "/positions/" in path and utc(10, 0) < at:
                looks.append(at)
                return (FAULTS["503"], "before") if len(looks) <= 6 else None
        r, b, _, _ = session(plan, path=hold, partial=3)
        r.run(max_minutes=8)
        gaps = [(y - x).total_seconds() for x, y in zip(looks, looks[1:7])]
        self.assertLessEqual(max(gaps), 6)
        self.assertEqual([o["qty"] for o in b._all() if o["type"] == "stop" and o["status"] == "new"], ["3"])


if __name__ == "__main__":
    unittest.main()
