"""An entry that fills in part: its own stop sleeps until the rest has filled, so the part is bare. In every exit mode."""
import unittest

from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_paper import calls, hold, kinds
from trading import exposure


def measured(r, b):
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in b.executions("QQQ", "").items()}
    return exposure.report(b.orders_, "t", r.now(), (), ex)


def slow(r, wire, clock, s):
    """Every request takes ``s`` seconds."""
    def send(*a):
        clock.sleep(s / 2)
        out = wire(*a)
        clock.sleep(s / 2)
        return out
    r.broker.http = send


class PartEntry(unittest.TestCase):
    def test_the_part_is_covered_within_the_limit(self):
        for lag, most in ((0, 1.51), (0.15, 3), (0.28, 4.7)):
            with self.subTest(lag=lag):
                r, b, w, clock = session(path=hold, partial=20)
                slow(r, w, clock, lag)
                r.run(max_minutes=20)
                x = measured(r, b)["positions"][0]
                self.assertLess(x["entry_no_stop_s"], most)
                self.assertEqual((x["exit_no_stop_s"], x["other_no_stop_s"]), (0.0, 0.0))
                self.assertEqual([c[1:3] for c in calls(b, "stop")], [(20, 100.2)])
                self.assertEqual(b.held_for_stops("sell"), 20)
                self.assertIn("part_covered", kinds(r))

    def test_a_broker_too_slow_to_protect_a_part_gets_no_entry(self):
        for lag in (0.35, 0.55, 2.0):
            with self.subTest(lag=lag):
                r, b, w, clock = session(path=hold, partial=20)
                slow(r, w, clock, lag)
                r.run(max_minutes=20)
                self.assertEqual(calls(b, "entry"), [])
                self.assertIn("broker_slow", [e.get("reason") for e in r.events])

    def test_every_request_around_the_entry_fails_once(self):
        """One stop, exactly the part, whatever is lost; what takes longer is a breach, not a silence."""
        r, b, w, _ = session(path=hold, partial=20)
        r.run(max_minutes=10)
        first = next(n for n, m, *_ in w.seen if m == "POST")
        for n in range(first, first + 18):
            for fault in ("timeout", "503", "empty"):
                for when in ("before", "after"):
                    with self.subTest(n=n, fault=fault, when=when):
                        r, b, w, _ = session(lambda i, m, p, at: (FAULTS[fault], when) if i == n else None, path=hold, partial=20)
                        r.run(max_minutes=20)
                        self.assertEqual(int(float((b.position("QQQ") or {"qty": 0})["qty"])), b.held_for_stops("sell"))
                        self.assertLessEqual(len(calls(b, "stop")), 1)
                        rep = measured(r, b)
                        self.assertTrue(rep["status"] == "ok" or r.failed, rep)

    def test_a_refused_stop_goes_the_old_way(self):
        r, b, w, _ = session(path=hold, partial=20, stop_fail=True)
        r.run(max_minutes=20)
        self.assertIn("part_cover_failed", kinds(r))
        self.assertIsNone(b.position("QQQ"))                    # no stop to be had: closed
        self.assertTrue(r.failed)

    def test_a_whole_entry_is_as_before(self):
        r, b, w, _ = session(path=hold)
        r.run(max_minutes=20)
        self.assertEqual(calls(b, "stop"), [])
        self.assertNotIn("part_covered", kinds(r))


if __name__ == "__main__":
    unittest.main()
