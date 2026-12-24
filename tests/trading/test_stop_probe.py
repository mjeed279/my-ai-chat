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
        r = p.run(8)
        self.assertEqual((r["result"]["net"], r["result"]["never_reversed"], r["result"]["position_left"], r["exposure"]["status"]), (0.0, True, 0.0, "ok"))
        by = {k: [x["no_stop_s"] for x in r["rounds"] if x["how"] == k] for k in ("far", "twice", "cancel")}
        self.assertEqual((max(by["far"]), max(by["twice"])), (0.0, 0.0))
        self.assertGreaterEqual(min(by["cancel"]), 2)
        twice = [x for x in r["rounds"] if x["how"] == "twice"]
        self.assertTrue(all(x["old_filled"] + x["successor_qty"] == 6 for x in twice))

    def test_a_successor_for_the_whole_size_is_named(self):
        p, b = probe(parts=True, exit_delay=2)
        real = b.move_stop

        def loose(oid, stop, cid):
            if "-y-" in cid:
                b.race = "loose"
            return real(oid, stop, cid)
        b.move_stop = loose
        r = p.run(2)
        self.assertTrue(r["rounds"][1]["TOO_LARGE"])


if __name__ == "__main__":
    unittest.main()
