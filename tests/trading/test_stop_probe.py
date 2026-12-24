"""The live experiment, first against the invented broker."""
import contextlib
import io
import json
import random
import unittest
from datetime import datetime, timezone

from tests.trading.stop_fake import StopAlpaca, StopWire, own
from tests.trading.test_paper import Clock, history, utc
from trading.paper import AlpacaPaper
from trading.bracket_probe import Refused
from trading.stop_probe import StopProbe, attribute, brief, exit_code, quietly, race, run_ok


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
        p.b.executions = lambda *a: {} if not n.append(1) and len(n) < 25 else real(*a)
        r = p.run(9)
        self.assertEqual(len(r["rounds"]), 1)
        self.assertIn("Halt", r["halted"])
        self.assertIsNone(b.position("QQQ"))

    def test_records_that_never_add_up_still_leave_the_evidence(self):
        p, b = probe(exit_delay=2)
        p.b.executions = lambda *a: {}
        r = p.run(9)
        self.assertIn("records", r["halted"])
        self.assertTrue(r["raw_orders"])
        self.assertIsNone(b.position("QQQ"))

    def test_an_old_price_or_somebody_else_ends_it(self):
        p, b = probe(quote_age=5)
        self.assertIn("no fresh quote", p.run(2)["halted"])
        self.assertEqual(b.orders_, [])
        p, b = probe()
        b._add(dict(client_order_id="somebody", side="buy", type="limit", qty="1", filled_qty="0", status="new"))
        self.assertIn("not alone", p.run(2)["halted"])
        self.assertEqual([o["status"] for o in b.orders_], ["new"])       # it is not ours: it stays

    def test_somebody_else_appears_in_the_middle_of_a_round(self):
        for what in ("order", "shares"):
            p, b = probe(parts=True, exit_delay=2)
            send, theirs = b.move_stop, []

            def moved(*a):
                if not theirs:
                    theirs.append(b._add(dict(client_order_id="somebody", side="buy", type="limit" if what == "order" else "market", qty="7", filled_qty="0", status="new", limit_price="90")))
                    if what == "shares":
                        b._fill(theirs[0], 7, 100.0)
                return send(*a)
            b.move_stop = moved
            out = p.run(9)
            self.assertIn("Halt", out["halted"])
            self.assertFalse(run_ok(out))
            ours = sum((1 if o["side"] == "buy" else -1) * own(o) for o in b._all() if o is not theirs[0])
            self.assertEqual(ours, 0, what)                                 # all of ours is sold, and not one share of theirs
            self.assertEqual((b.position("QQQ") or {}).get("qty"), "7" if what == "shares" else None)
            self.assertEqual(theirs[0]["status"], "new" if what == "order" else "filled")

    def test_an_old_order_that_no_day_shows_is_found_before_the_start(self):
        clock = Clock(utc(10, 0))
        b = StopAlpaca(clock, history(lambda m: 100.0))
        b.orders_.clear()
        b._add(dict(client_order_id="last-month", side="sell", type="limit", qty="1", filled_qty="0", status="new"))
        b.orders = lambda *a: []
        with self.assertRaises(Refused):
            StopProbe(AlpacaPaper("PK-test", "s", http=StopWire(b), sleep=clock.sleep), "QQQ", "SPY", sleep=clock.sleep, now=clock.now, qty=6)

    def test_the_verdict_comes_from_executions_not_from_the_sizes_shown(self):
        """As Alpaca shows it: qty 6, filled 5, after 5 of 6 were sold. Adding those up would say 11 of 6."""
        o = lambda i, qty, filled, status, **kw: {"id": i, "qty": str(qty), "filled_qty": str(filled), "status": status, **kw}  # noqa: E731
        rows = lambda status, filled=5: [o("a", 6, 5, "replaced", replaced_by="b"), o("b", 6, filled, status, replaces="a")]  # noqa: E731
        ex = lambda n: {"a": [(0, -5, 1)], **({"b": [(0, -n, 1)]} if n else {})}  # noqa: E731
        self.assertEqual([race(rows("canceled"), ex(0))["verdict"], race(rows("filled", 6), ex(1))["verdict"], race(rows("filled", 6), ex(6))["verdict"], race([], {})["verdict"]],
                         ["seen_not_finished", "seen_correct", "failed", "untested"])

    def test_a_time_without_a_stop_goes_to_its_own_round(self):
        t = lambda s: datetime(2026, 1, 20, 15, 0, s, tzinfo=timezone.utc)  # noqa: E731
        keys = ("no_stop_s", "entry_no_stop_s", "exit_no_stop_s", "other_no_stop_s", "flipped", "working_s", "triggered_s", "unknown_s", "without_s")
        pos = lambda s, n: {"start": t(s).isoformat(), **dict.fromkeys(keys, n)}  # noqa: E731
        rows = [{"id": f"e{n}", "client_order_id": f"p-e-{n}"} for n in (1, 2, 3)]
        rounds = [{"round": 1}, {"round": 2}, {"round": 3}]
        attribute(rounds, [pos(5, 1), pos(30, 3)], rows, {"e1": [(t(5), 6, 1)], "e3": [(t(30), 6, 1)]}, "p")       # the second never filled
        self.assertEqual([r.get("no_stop_s") for r in rounds], [1, None, 3])
        with self.assertRaises(RuntimeError):
            attribute([{"round": 1}], [pos(5, 1), pos(30, 3)], rows, {"e1": [(t(5), 6, 1)]}, "p")

    def test_a_clean_run_that_showed_nothing_is_not_a_success(self):
        p, b = probe(exit_delay=2)
        out = p.run(3)
        self.assertEqual((run_ok(out), out["race"]["verdict"]), (True, "untested"))
        self.assertEqual((exit_code(out), exit_code({**out, "race": {"verdict": "seen_correct"}}), exit_code({**out, "halted": "x"})), (3, 0, 1))

    def test_nothing_that_is_raised_is_printed(self):
        def bad():
            raise RuntimeError("order 1234 sold 6 at 739.38")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(quietly(bad), 1)
        self.assertEqual(json.loads(out.getvalue()), {"failed": "RuntimeError"})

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
