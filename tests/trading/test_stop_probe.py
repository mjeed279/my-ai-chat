"""The live experiment, first against the invented broker."""
import json
import random
import unittest

from tests.trading.stop_fake import StopAlpaca, StopWire
from tests.trading.test_paper import Clock, history, utc
from trading.paper import AlpacaPaper
from trading.stop_probe import StopProbe, brief


def probe(**kw):
    clock = Clock(utc(10, 0))
    b = StopAlpaca(clock, history(lambda m: 100.0), **kw)
    b.orders_.clear()                                         # nobody else in this symbol
    p = StopProbe(AlpacaPaper("PK-test", "s", http=StopWire(b), sleep=clock.sleep), "QQQ", "SPY", sleep=clock.sleep, now=clock.now, qty=6, rng=random.Random(1))
    p.quote2 = b.quote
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
        self.assertEqual([[a["meaning"] for a in x["asked_again"]] for x in r["rounds"]], [["refused", "refused"]] * 2)

    def lost(self, second):
        """What the broker does with the request that comes again: ``second(broker, old, stop, cid)`` -> (status, answer)."""
        p, b = probe(exit_delay=20)
        http, asked = p.b.http, []

        def send(method, url, headers, body=None):
            if method == "PATCH":
                old = url.rsplit("/", 1)[1]
                asked.append(old)
                if asked.count(old) > 1:
                    return second(b, old, body)
            return http(method, url, headers, body)
        p.b.http = send
        return p.run(6, ("lost",)), b

    def test_the_same_order_shown_again_is_no_second_order(self):
        def show(b, old, body):
            o = b.by_client_id(body["client_order_id"])
            return (200, o) if o else (422, {"message": "order is not replaceable"})
        r, b = self.lost(show)
        self.assertEqual((r.get("halted"), r["rounds_complete"]), (None, 6))
        self.assertEqual([a["meaning"] for a in r["rounds"][0]["asked_again"]], ["same order shown again", "refused"])

    def test_a_second_order_ends_it_whatever_the_answer_says(self):
        def twice(says):
            def second(b, old, body):
                if not body["client_order_id"].split("-")[-2] == "z":
                    return 422, {"message": "order is not replaceable"}
                o = b._add({**{k: v for k, v in b.order(old).items() if k in ("symbol", "side", "type", "qty", "stop_price")}, "client_order_id": body["client_order_id"], "status": "new", "filled_qty": "0", "replaces": old})
                return (200, o) if says else (422, {"message": "no"})
            return second
        for says in (True, False):
            r, b = self.lost(twice(says))
            self.assertIn("Halt", r["halted"])
            self.assertLess(r["rounds_complete"], 1)
            self.assertIsNone(b.position("QQQ"))
            self.assertEqual([o["id"] for o in b._all() if o["status"] in ("new", "accepted", "held", "partially_filled")], [])

    def test_the_looks_for_a_lost_answer_are_counted(self):
        p, b = probe(exit_delay=2)
        p.b.by_client_id = lambda cid: None
        r = p.run(6, ("lost",))
        self.assertIn("cannot be found", r["halted"])
        self.assertEqual(r["raw_orders"] and r["rounds_complete"], 0)

    def test_an_old_price_or_somebody_else_ends_it(self):
        p, b = probe(quote_age=5)
        self.assertIn("no fresh quote", p.run(2)["halted"])
        self.assertEqual(b.orders_, [])
        p, b = probe()
        b._add(dict(client_order_id="somebody", side="buy", type="limit", qty="1", filled_qty="0", status="new"))
        self.assertIn("not alone", p.run(2)["halted"])
        self.assertEqual(len(b.orders_), 1)

    def test_what_is_printed_in_public_names_no_order_and_no_price(self):
        p, b = probe(parts=True, exit_delay=2)
        out = p.run(9)
        text = json.dumps(brief(out))
        for o in b._all():
            for k in ("id", "client_order_id"):
                self.assertNotIn(f'"{o[k]}"', text)
        self.assertNotIn("100.", text)
        self.assertEqual((brief(out)["rounds_complete"], brief(out)["verdict"]), (9, "seen_correct"))


if __name__ == "__main__":
    unittest.main()
