"""The live experiment, first against the invented broker."""
import random
import unittest

from tests.trading.stop_fake import StopAlpaca, StopWire
from tests.trading.test_paper import Clock, history, utc
from trading.paper import AlpacaPaper
from trading.stop_probe import StopProbe


def probe(**kw):
    clock = Clock(utc(10, 0))
    b = StopAlpaca(clock, history(lambda m: 100.0), **kw)
    b.foreign_open["status"] = "canceled"
    p = StopProbe(AlpacaPaper("PK-test", "s", http=StopWire(b), sleep=clock.sleep), "QQQ", "SPY", sleep=clock.sleep, now=clock.now, qty=6, rng=random.Random(1))
    p.quote = lambda s: b._last().close
    return p, b


class Probe(unittest.TestCase):
    def test_it_measures_both_exits_and_leaves_nothing(self):
        p, b = probe(parts=True, exit_delay=2)
        r = p.run(9)
        self.assertEqual((r["result"]["net"], r["result"]["never_reversed"], r["result"]["position_left"], r["exposure"]["status"]), (0.0, True, 0.0, "ok"))
        by = {k: [x["no_stop_s"] for x in r["rounds"] if x["how"] == k] for k in ("far", "twice", "cancel")}
        self.assertEqual((max(by["far"]), max(by["twice"])), (0.0, 0.0))
        self.assertGreaterEqual(min(by["cancel"]), 2)
        twice = [x for x in r["rounds"] if x["how"] == "twice"]
        self.assertEqual(r["race"]["verdict"], "seen_correct")
        self.assertEqual((r["windows"]["all_whole_s"]["n"], r["windows"]["filled_in_parts_whole_s"]["n"]), (8, 7))         # "near" does not trigger here
        self.assertTrue(all(x["window"]["old_status"] == "replaced" and x["window"]["whole_s"] >= x["window"]["move_s"] for x in r["rounds"] if x["how"] != "cancel"))
        self.assertTrue(all(x["matched"] and x["matching"][-1]["sold_by_old"] + x["matching"][-1]["can_still_sell"] == 6 for x in twice))

    def test_a_successor_for_the_whole_size_is_named(self):
        p, b = probe(parts=True, exit_delay=2)
        real = b.move_stop

        def loose(oid, stop, cid):
            if "-y-" in cid:
                b.race = "loose"
            return real(oid, stop, cid)
        b.move_stop = loose
        r = p.run(9)
        self.assertEqual(len(r["rounds"]), 1)                   # nothing after it
        self.assertIn("Halt", r["halted"])
        self.assertEqual((r["race"]["verdict"], r["result"]["position_left"]), ("failed", 0.0))

    def test_a_race_that_did_not_happen_is_not_a_pass(self):
        p, b = probe(exit_delay=2)
        r = p.run(3)
        self.assertEqual((r["race"]["verdict"], r["race"]["after_a_partial_fill"], r.get("halted")), ("untested", [], None))
        self.assertGreater(r["race"]["replaced"], 0)
        self.assertTrue(all(x["submitted_at"] for x in r["raw_orders"]))

    def test_an_account_that_does_not_add_up_ends_it(self):
        p, b = probe(exit_delay=2)
        real, n = p.b.executions, []
        p.b.executions = lambda *a: {} if not n.append(1) and len(n) < 5 else real(*a)
        r = p.run(9)
        self.assertEqual(len(r["rounds"]), 1)
        self.assertIn("cannot be verified", r["halted"])

    def test_records_that_never_add_up_still_leave_the_evidence(self):
        p, b = probe(exit_delay=2)
        p.b.executions = lambda *a: {}
        r = p.run(9)
        self.assertIn("records", r["halted"])
        self.assertTrue(r["raw_orders"])
        self.assertIsNone(b.position("QQQ"))

    def test_a_lost_answer_leaves_one_successor(self):
        p, b = probe(exit_delay=2)
        r = p.run(2, ("lost",))
        self.assertEqual((r.get("halted"), r["rounds_complete"], [x["successors"] for x in r["rounds"]]), (None, 2, [1, 1]))
        self.assertEqual([[a["status"] for a in x["asked_again"]] for x in r["rounds"]], [[422, 422]] * 2)


if __name__ == "__main__":
    unittest.main()
