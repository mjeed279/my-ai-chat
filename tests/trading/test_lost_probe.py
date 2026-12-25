"""The six rounds with a lost answer, first against the invented broker and a connection that is really cut."""
import http.client
import json
import random
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

from tests.trading.stop_fake import StopAlpaca, StopWire, own
from tests.trading.test_network_faults import FAULTS, Killed
from tests.trading.test_paper import Clock, history, utc
from trading import lost_probe
from trading.bracket_probe import Foreign, Probe
from trading.lost_probe import WANTED, LostProbe, cut, public
from trading.paper import CALL_S, AlpacaPaper
from trading.stop_probe import run_ok

LIVE = ("new", "accepted", "held", "partially_filled")


def probe(arrives=lambda n: True, late=0, cost=0.14, **kw):
    clock = Clock(utc(10, 0))
    b = StopAlpaca(clock, history(lambda m: 100.0), exit_delay=kw.pop("exit_delay", 12), **kw)
    b.orders_.clear()
    b.account = lambda: {"cash": "100000", "status": "ACTIVE", "trading_blocked": False, "account_blocked": False}
    wire = StopWire(b)

    def slow(*a):
        clock.sleep(cost)
        return wire(*a)
    p = LostProbe(AlpacaPaper("PK-test", "s", http=slow, sleep=clock.sleep), "QQQ", "SPY", sleep=clock.sleep, now=clock.now, qty=6, rng=random.Random(1))
    p.quote2, n = b.quote, []

    def cutter(method, url, headers, body):
        n.append(1)
        if arrives(len(n)):
            if late:
                b.moves_due.append((clock.now() + timedelta(seconds=late), url.rsplit("/", 1)[1], float(body["stop_price"]), body["client_order_id"]))
            else:
                b.move_stop(url.rsplit("/", 1)[1], float(body["stop_price"]), body["client_order_id"])
    p.cutter = cutter
    return p, b, clock


class Lost(unittest.TestCase):
    def ended(self, b):
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual([o["id"] for o in b._all() if o["status"] in LIVE], [])

    def test_the_three_cases_are_told_apart(self):
        p, b, _ = probe()
        out = p.run()
        self.assertEqual((out.get("halted"), len(out["rounds"]), run_ok(out), out["not_shown"]), (None, 6, True, []))
        self.assertEqual([out["shown"][c] for c in WANTED], [2, 2, 2])
        self.assertEqual([r["arrived"] for r in out["rounds"]], [True, True, False] * 2)
        self.assertTrue(all(r["one_successor"] and r["exit_no_stop_s"] == 0 for r in out["rounds"]))
        self.ended(b)

    def test_a_cut_that_never_arrived_does_not_stand_for_one_that_did(self):
        p, b, _ = probe(arrives=lambda n: False)
        out = p.run()
        self.assertEqual((run_ok(out), out["not_shown"], out["shown"]["cut and never arrived"]), (True, [WANTED[1]], 2))
        self.ended(b)

    def test_a_connection_that_fails_while_it_is_cut_may_have_arrived(self):
        for arrives in (True, False):
            p, b, _ = probe(arrives=lambda n: arrives)
            real = p.cutter

            def cutter(*a):
                real(*a)
                raise ConnectionResetError("in the middle")
            p.cutter = cutter
            out = p.run()
            self.assertEqual((out.get("halted"), out["rounds"][1]["cut_failed"], out["rounds"][1]["arrived"]), (None, "ConnectionResetError", arrives))
            self.ended(b)

    def test_whatever_breaks_the_shares_are_sold_and_the_evidence_is_kept(self):
        for error in (ValueError("a defect of ours"), AttributeError("x")):
            p, b, _ = probe()

            def cutter(*a, error=error):
                raise error
            p.cutter = cutter
            out = p.run()
            self.assertIn(type(error).__name__, out["halted"])
            self.assertTrue(out["orders"] and out["executions"])
            self.assertFalse(run_ok(out))
            self.ended(b)

    def test_a_job_that_is_ended_sells_first(self):
        p, b, _ = probe()

        def cutter(*a):
            raise KeyboardInterrupt
        p.cutter = cutter
        with self.assertRaises(KeyboardInterrupt):
            p.run()
        self.ended(b)

    def test_a_request_that_arrives_after_everything_was_looked_up(self):
        """Late by 4, 12 or 14 s: found in the search, or refused behind the one that was sent again. One successor."""
        for late in (4, 9.9, 12, 14):
            with self.subTest(late=late):
                p, b, _ = probe(late=late, exit_delay=30)
                out = p.run()
                self.assertIsNone(out.get("halted"))
                self.assertTrue(all(r["one_successor"] for r in out["rounds"]))
                self.assertEqual(len(b.patched), len(set(b.patched)))
                self.ended(b)

    def test_the_search_ends_in_time_however_slow_each_answer_is(self):
        for cost in (0.14, 1.0, 2.2):
            p, b, clock = probe(cost=cost)
            p.b.http, real = (lambda *a: (clock.sleep(min(cost, p.left())), (404, {}))[1]), p.b.http
            t, out = clock.now(), {}
            self.assertIsNone(p.search("nothing", out))
            self.assertLessEqual((clock.now() - t).total_seconds(), lost_probe.LOST_S + 0.06, cost)
        self.assertEqual(p.left(), CALL_S)

    def test_a_second_order_ends_it_whatever_the_answer_says(self):
        for says in (True, False):
            p, b, _ = probe()
            http = p.b.http

            def send(method, url, headers, body=None, http=http, b=b, says=says):
                if method == "PATCH" and "-z-" in body["client_order_id"]:
                    old = b.order(url.rsplit("/", 1)[1])
                    o = b._add({**{k: old[k] for k in ("symbol", "side", "type", "qty", "stop_price") if k in old}, "client_order_id": body["client_order_id"], "status": "new", "filled_qty": "0", "replaces": old["id"]})
                    return (200, o) if says else (422, {"message": "no"})
                return http(method, url, headers, body)
            p.b.http = send
            out = p.run()
            self.assertIn("Halt", out["halted"])
            self.assertEqual((len(out["rounds"]), out["rounds_complete"], run_ok(out)), (1, 0, False))
            self.ended(b)

    def test_the_same_order_shown_again_is_harmless(self):
        p, b, _ = probe()
        http = p.b.http

        def send(method, url, headers, body=None):
            have = b.by_client_id(body["client_order_id"]) if method == "PATCH" else None
            return (200, have) if have else http(method, url, headers, body)
        p.b.http = send
        out = p.run()
        self.assertEqual((out.get("halted"), out["not_shown"]), (None, []))
        self.assertEqual([x["meaning"] for x in out["rounds"][0]["asked_again"]], ["same order shown again", "refused"])

    def test_no_credit_and_six_rounds_only(self):
        p, b, _ = probe()
        b.account = lambda: {"cash": "9000", "status": "ACTIVE", "trading_blocked": False, "account_blocked": False}
        with self.assertRaises(RuntimeError):
            p.run()
        self.assertEqual(b.orders_, [])
        self.assertEqual(len(lost_probe.CASES), 6)
        with self.assertRaises(SystemExit), open("/dev/null", "w") as null:
            import contextlib
            with contextlib.redirect_stderr(null):
                lost_probe.main(["--send-paper-orders", "--out", "x", "--rounds", "7"])
        with self.assertRaises(TypeError):
            p.run(7)

    def test_the_public_part_names_nothing_of_the_account(self):
        p, b, _ = probe(parts=True)
        out = p.run()
        text = json.dumps(public(out))
        for o in b._all():
            self.assertNotIn(o["client_order_id"], text)
            self.assertNotIn(f'"{o["id"]}"', text)
        self.assertNotIn("100", text)
        self.assertEqual(sum(own(o) * (1 if o["side"] == "buy" else -1) for o in b._all()), 0)

    def test_the_connection_is_really_cut_and_the_request_arrives_whole(self):
        got, done = [], threading.Event()

        class H(BaseHTTPRequestHandler):
            def do_PATCH(self):
                got.append((self.path, self.headers["X"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                done.set()

            def log_message(self, *a):
                pass
        s = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            self.assertIsNone(cut("PATCH", f"http://127.0.0.1:{s.server_port}/v2/orders/1", {"X": "y"}, {"stop_price": "1.00"}, http.client.HTTPConnection, source_address=None))
            self.assertTrue(done.wait(5))
        finally:
            s.shutdown()
            s.server_close()
        self.assertEqual(got, [("/v2/orders/1", "y", {"stop_price": "1.00"})])


class Dead(unittest.TestCase):
    """The probe itself dies, at any request. A second process ends what it left, and nothing else."""

    def left(self, b, skip=()):
        return sum((1 if o["side"] == "buy" else -1) * own(o) for o in b._all() if o["id"] not in skip)

    def clean(self, b, clock, plan=None):
        wire = StopWire(b, plan)
        return Probe.clean_up(AlpacaPaper("PK-test", "s", http=wire, sleep=clock.sleep), "QQQ", "SPY", clock.sleep, clock.now), wire

    def test_at_every_request_beside_somebody_else(self):
        p, b, clock = probe(exit_delay=2)
        n_all, http = [0], p.b.http
        p.b.http = lambda *a: (n_all.__setitem__(0, n_all[0] + 1), http(*a))[1]
        p.run()
        some, inherited, foreign = 0, 0, 0
        for n in range(1, n_all[0] // 3, 1):                                       # two whole rounds, every case once
            for when in ("before", "after"):
                for theirs in (None, "shares", "order"):
                    if theirs and n % 5:
                        continue
                    p, b, clock = probe(exit_delay=2, parts=n % 2 == 0, race="part" if n % 3 == 0 else None)
                    http, count, their = p.b.http, [0], []

                    def dies(*a, http=http, count=count, n=n, when=when):
                        count[0] += 1
                        if count[0] == n and when == "before":
                            raise Killed()
                        out = http(*a)
                        if count[0] == n:
                            raise Killed()
                        return out
                    p.b.http = dies
                    p.close = lambda: None                                          # a dead process cleans nothing
                    with self.assertRaises(Killed):
                        p.run()
                    if theirs:
                        o = b._add(dict(client_order_id="somebody", side="buy", type="limit" if theirs == "order" else "market", qty="7", filled_qty="0", status="new", limit_price="90"))
                        if theirs == "shares":
                            b._fill(o, 7, 100.0)
                        their.append(o["id"])
                    held = self.left(b, their)
                    self.clean(b, clock)
                    with self.subTest(n=n, when=when, theirs=theirs, held=held):
                        self.assertEqual(self.left(b, their), 0)
                        ours = [o for o in b._all() if o["id"] not in their]
                        self.assertEqual([o["id"] for o in ours if o["status"] in LIVE], [])
                        self.assertEqual((b.position("QQQ") or {}).get("qty"), "7" if theirs == "shares" else None)
                        for o in b._all():
                            if o["id"] in their:
                                self.assertEqual(o["status"], "new" if theirs == "order" else "filled")
                        some += bool(held)
                        inherited += any(o.get("_took") for o in ours)
                        foreign += bool(theirs) and bool(held)
        self.assertGreater(some, 30)
        self.assertGreater(inherited, 5)                                            # a moved stop with the fills of the one before
        self.assertGreater(foreign, 5)

    def held(self):
        """Killed in the middle of a stop that was moved after a partial fill: 6 bought, a part sold twice over."""
        p, b, clock = probe(exit_delay=30, race="part")
        o = p.b.submit_entry("QQQ", 6, 1, 99.0, f"{p.tag}-e-1")
        clock.sleep(1)
        stop = p.b.order(o["id"])["legs"][0]
        b.move_stop(stop["id"], 98.0, f"{p.tag}-x-1")
        self.assertTrue(any(x.get("_took") for x in b._all()))
        self.assertGreater(self.left(b), 0)
        return p, b, clock

    def test_the_clean_up_survives_lost_answers(self):
        _, b, clock = self.held()
        _, wire = self.clean(b, clock)
        for n, method, path, _ in wire.seen:
            for fault in ("reset", "wrong_shape", "503"):
                for when in ("before", "after"):
                    with self.subTest(n=n, fault=fault, when=when):
                        _, b, clock = self.held()
                        self.clean(b, clock, lambda i, m, p, at, n=n, fault=fault, when=when: (FAULTS[fault], when) if i == n else None)
                        self.assertEqual((self.left(b), [o["id"] for o in b._all() if o["status"] in LIVE]), (0, []))

    def test_what_is_not_explained_is_not_sold(self):
        """Somebody sold our shares by hand, or holds more than any execution shows: said aloud, nothing sold."""
        for qty in ("2", "-6", "60"):
            _, b, clock = self.held()
            for o in b._all():                                                      # the orders have ended already
                if o["status"] in LIVE:
                    o["status"] = "canceled"
            n = len(list(b._all()))
            b.position = lambda s, qty=qty: {"qty": qty}
            with self.assertRaises(Foreign):
                self.clean(b, clock)
            self.assertEqual(len(list(b._all())), n)

    def test_a_sale_that_ended_without_a_fill_is_sent_again(self):
        _, b, clock = self.held()
        send, n = b.submit_market, []

        def refused_once(*a):
            o = send(*a)
            n.append(a[3])
            if len(n) == 1:
                o = next(x for x in b._all() if x["client_order_id"] == a[3])
                o.update(status="canceled")
                o.pop("_fill_at", None)
            return o
        b.submit_market = refused_once
        self.clean(b, clock)
        self.assertEqual((self.left(b), len(set(n))), (0, 2))

    def test_two_clean_ups_at_once_sell_once(self):
        _, b, clock = self.held()
        send, again = b.submit_market, []

        def first(*a):
            if not again:
                again.append(1)
                self.clean(b, clock)                                                # the other one was a moment faster
            return send(*a)
        b.submit_market = first
        self.clean(b, clock)
        self.assertEqual(self.left(b), 0)
        self.assertEqual(sum(o["side"] == "sell" and o["client_order_id"].startswith("myai-probe-clean") for o in b._all()), 1)


if __name__ == "__main__":
    unittest.main()
