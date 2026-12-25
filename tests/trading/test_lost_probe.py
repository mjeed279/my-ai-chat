"""The six rounds with a lost answer, first against the invented broker and a connection that is really cut."""
import http.client
import json
import random
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

from tests.trading.stop_fake import StopAlpaca, StopWire, own
from tests.trading.test_paper import Clock, history, utc
from trading import lost_probe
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
        for error in (ValueError("a defect of ours"), KeyboardInterrupt(), AttributeError("x")):
            p, b, _ = probe()

            def cutter(*a, error=error):
                raise error
            p.cutter = cutter
            out = p.run()
            self.assertIn(type(error).__name__, out["halted"])
            self.assertTrue(out["orders"] and out["executions"])
            self.assertFalse(run_ok(out))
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


if __name__ == "__main__":
    unittest.main()
