"""T1: every request of the paper runner against every way the network can fail.

The runner talks to the simulated Alpaca of test_paper through the real client
(``AlpacaPaper``), so URLs, status codes and JSON shapes are exercised, not only method calls.
A fault hits one numbered request, before the broker acts ("lost request") or after it
("lost reply"). What must hold, whatever fails:

- the run returns; it never dies on an exception;
- no entry id is sent to the broker twice with effect, and the position never changes sign;
- the session ends flat, with nothing of ours working.

``Killed`` is not an error but the end of the process: a new run then continues.
"""
import http.client
import json
import socket
import ssl
import unittest
import urllib.error
import urllib.parse
from bisect import bisect_left, bisect_right
from datetime import timedelta

from tests.trading.test_paper import CFG, ET, FakeAlpaca, Clock, calls, history, hold, kinds, utc
from trading.paper import CALL_S, CANCEL_S, AlpacaPaper, BrokerError, Runner

BASE = "https://paper-api.alpaca.markets"


class Killed(BaseException):
    """The process ends here."""


def status(code):
    return lambda: (code, {"message": f"simulated {code}"})


def boom(make_exc, cost=0.0):
    """``cost``: seconds that pass before the caller learns of it. A timeout is not an instant error."""
    def f():
        raise make_exc()
    f.cost = cost
    return f


FAULTS = {
    "timeout": boom(lambda: TimeoutError("timed out"), CALL_S),
    "dns": boom(lambda: urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution")), 0.5),
    "tls": boom(lambda: urllib.error.URLError(ssl.SSLError("handshake failure")), 0.3),
    "reset": boom(lambda: ConnectionResetError(104, "Connection reset by peer")),
    "closed": boom(lambda: http.client.RemoteDisconnected("closed without response")),
    "partial": boom(lambda: http.client.IncompleteRead(b'{"id": "x', 100)),
    "bad_json": boom(lambda: json.JSONDecodeError("Expecting value", "<html>", 0)),
    "empty": lambda: (200, None),
    "wrong_shape": lambda: (200, {"oops": 1}),
    "429": status(429), "500": status(500), "502": status(502), "503": status(503), "504": status(504),
}


def cost(fault, method):
    """Seconds until the caller learns of it."""
    s = getattr(fault, "cost", 0.0)
    return min(s, CANCEL_S) if method == "DELETE" else s


def on_sale(b, own=lambda o: int(o.get("filled_qty") or 0)) -> int:
    """By how many shares our working stops and exits together exceed the position: were they all to fill, it would turn."""
    q = sum((1 if o["side"] == "buy" else -1) * own(o) for o in b._all())
    asleep = {x["id"] for o in b.orders_ if o["status"] != "filled" for x in o.get("legs") or []}
    mine = {x["id"] for o in b.orders_ if str(o["client_order_id"]).startswith("t-") for x in (o, *(o.get("legs") or []))}
    out = sum(int(float(o["qty"])) - int(o.get("filled_qty") or 0) for o in b._all() if o["status"] in ("new", "accepted", "partially_filled", "pending_new") and o["id"] not in asleep
              and o["type"] in ("stop", "market") and o["id"] in mine and o["client_order_id"].split("-")[1:2] != ["e"] and (o["side"] == "sell") == (q >= 0))
    return int(out - abs(q))


class Wire:
    """HTTP in, FakeAlpaca out. ``plan(n, method, path, at)`` -> None or (fault, "before"|"after").
    ``over``: the most that ``on_sale`` ever was after a request of this process."""
    over, own = -10 ** 9, staticmethod(lambda o: int(o.get("filled_qty") or 0))

    def __init__(self, fake, plan=None):
        self.b, self.plan, self.n, self.seen, self.signs, self.hits = fake, plan, 0, [], [], []

    def answer(self, method, path, body):
        u = urllib.parse.urlparse(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path == "/v2/clock":
                return 200, self.b.clock()
            if u.path == "/v2/account":
                return 200, self.b.account()
            if u.path.startswith("/v2/positions/"):
                p = self.b.position("QQQ")
                return (200, p) if p else (404, {"message": "position does not exist"})
            if u.path == "/v2/orders:by_client_order_id":
                o = self.b.by_client_id(q["client_order_id"])
                return (200, o) if o else (404, {"message": "order not found"})
            if u.path == "/v2/account/activities/FILL":
                return 200, [{"id": f"{k}-{i}", "order_id": k, "symbol": getattr(self.b, "symbol", "QQQ"), "side": "buy" if n > 0 else "sell", "qty": str(abs(n)), "price": str(px),
                              "transaction_time": t.replace(tzinfo=ET).isoformat()} for k, rows in self.b.executions("QQQ", q["after"]).items() for i, (t, n, px) in enumerate(rows)]
            if u.path == "/v2/orders" and method == "GET" and q["status"] == "open":
                return 200, [o for o in self.b._all() if o["status"] in ("new", "accepted", "held", "partially_filled", "pending_cancel", "pending_new")]
            if u.path == "/v2/orders" and method == "GET":
                return 200, self.b.orders("QQQ", q["after"])
            if u.path == "/v2/orders":
                qty, side, cid = float(body["qty"]), 1 if body["side"] == "buy" else -1, body["client_order_id"]
                if body.get("order_class") == "oto":
                    return 200, self.b.submit_entry("QQQ", qty, side, float(body["stop_loss"]["stop_price"]), cid)
                if body["type"] == "stop":
                    return 200, self.b.submit_stop("QQQ", qty, side, float(body["stop_price"]), cid)
                return 200, self.b.submit_market("QQQ", qty, side, cid)
            oid = u.path.rsplit("/", 1)[1]
            return (200, self.b.order(oid)) if method == "GET" else (204, self.b.cancel(oid))
        except RuntimeError as e:                              # the fake's "... -> 403: reason"
            head, _, msg = str(e).partition(": ")
            return int(head.rsplit(" ", 1)[1]), {"message": msg}

    def __call__(self, *a, **kw):
        try:
            return self.send(*a, **kw)
        finally:
            self.over = max(self.over, on_sale(self.b, self.own))

    def send(self, method, url, headers, body=None):
        self.n += 1
        path = url[len(BASE):]
        self.seen.append((self.n, method, path.split("?")[0], self.b.c.t))
        hit = self.plan(self.n, method, path, self.b.c.t) if self.plan else None
        if hit:
            self.hits.append(self.b.c.t)
        if hit and hit[1] == "before":
            self.b.c.sleep(cost(hit[0], method))
            return hit[0]()
        out = self.answer(method, path, body)
        out = (out[0], json.loads(json.dumps(out[1], default=str)))         # what really crosses a wire
        q = (self.b.position("QQQ") or {}).get("qty", "0")
        self.signs.append((self.b.c.t, float(q)))
        if hit:
            self.b.c.sleep(cost(hit[0], method))
            return hit[0]()
        return out


TAPES = {}


def tape(path):
    if path not in TAPES:
        TAPES[path] = history(**({"today_path": path} if path else {}))
    return TAPES[path]


def session(plan=None, start=utc(9, 55), minutes=80, data=None, path=None, fake=None, clock=None, **kw):
    clock = clock or Clock(start)
    data = data or tape(path)
    fake = fake or FakeAlpaca(clock, data, **kw)
    wire = Wire(fake, plan)
    broker = AlpacaPaper("PK-test", "s", http=wire, sleep=clock.sleep)

    def bars_fn(sym, s, e):
        lo, hi = s.astimezone(ET).replace(tzinfo=None), e.astimezone(ET).replace(tzinfo=None)
        return data[bisect_left(fake.at, lo):bisect_right(fake.at, hi - timedelta(minutes=1))]

    r = Runner(CFG, broker, bars_fn, now_fn=clock.now, sleep_fn=clock.sleep, log=lambda line: None)
    return r, fake, wire, clock


def ours_working(b):
    return [o["client_order_id"] for o in b._all() if o["status"] in ("new", "accepted", "held", "partially_filled")
            and o["client_order_id"] != "someone-else-limit"]


class Matrix(unittest.TestCase):
    def check(self, b, wire, runs, label):
        ids = [c[-1] for c in calls(b, "entry")]
        self.assertEqual(len(ids), len(set(ids)), label)
        self.assertLessEqual(len(ids), 1, label)
        self.assertGreaterEqual(min([q for _, q in wire.signs] or [0]), 0, f"{label}: position reversed")
        self.assertIsNone(b.position("QQQ"), f"{label}: not flat, events {kinds(runs[-1])[-6:]}")
        self.assertEqual(ours_working(b), [], label)

    def requests(self, **kw):
        """The requests of a clean session around its entry (10:00) and exit (11:00)."""
        r, b, wire, _ = session(**kw)
        r.run(max_minutes=80)
        self.check(b, wire, [r], "clean")
        near = [x for x in wire.seen if any(utc(h, m) <= x[3] <= utc(h, m, 50) for h, m in ((10, 0), (11, 0)))]
        return near, {x[2].rsplit("/", 1)[0] + x[1] for x in near}

    def test_every_request_with_every_fault(self):
        near, shapes = self.requests()
        self.assertGreaterEqual(len(shapes), 5)
        start = [1, 2, 3, 4, 5, 6]                               # account, clock, first book
        numbers = start + [x[0] for x in near]
        changing = {x[0] for x in near if x[1] != "GET"}
        for n in numbers:
            for name, f in FAULTS.items():
                for when in (("before", "after") if n in changing else ("before",)):
                    label = f"request {n} {name} {when}"
                    with self.subTest(label):
                        r, b, wire, _ = session(lambda i, *_: (f, when) if i == n else None)
                        r.run(max_minutes=80)
                        self.check(b, wire, [r], label)

    def test_outage_from_any_changing_request_ends_flat(self):
        """The network goes away at the worst moment and stays away for ten minutes."""
        near, _ = self.requests()
        for n, method, path, t0 in [x for x in near if x[1] != "GET"]:
            for when in ("before", "after"):
                label = f"outage from {method} {path} {when}"
                with self.subTest(label):
                    t = {}

                    def plan(i, m, p, at):
                        if i == n:
                            t["end"] = at + timedelta(minutes=10)
                            return FAULTS["timeout"], when
                        return (FAULTS["timeout"], "before") if "end" in t and at < t["end"] else None
                    r, b, wire, _ = session(plan)
                    r.run(max_minutes=120)
                    self.check(b, wire, [r], label)
                    self.assertIn("broker_outage", kinds(r), label)
                    self.assertIn("broker_back", kinds(r), label)
                    self.assertTrue(r.failed, label)             # the owner sees a red job

    def test_process_killed_at_every_changing_request(self):
        near, _ = self.requests()
        for n, method, path, _ in [x for x in near if x[1] != "GET"]:
            for when in ("before", "after"):
                label = f"killed at {method} {path} {when}"
                with self.subTest(label):
                    r, b, wire, clock = session(lambda i, *_: (boom(Killed), when) if i == n else None)
                    with self.assertRaises(Killed):
                        r.run(max_minutes=80)
                    clock.sleep(600)
                    r2, _, wire2, _ = session(fake=b, clock=clock, data=b.bars)
                    r2.run(max_minutes=400)
                    wire2.signs += wire.signs
                    self.check(b, wire2, [r2], label)


class Unknown(unittest.TestCase):
    def lose(self, match, fault="timeout", when="after", until=None, times=1):
        left = [times]

        def plan(i, method, path, at):
            if match(method, path, at) and left[0] > 0 and (until is None or at < until):
                left[0] -= 1
                return FAULTS[fault], when
        return plan

    def test_accepted_entry_with_a_lost_reply_is_adopted_not_resent(self):
        r, b, wire, _ = session(self.lose(lambda m, p, at: m == "POST"), path=hold)
        r.run(max_minutes=15)
        self.assertEqual(len(calls(b, "entry")), 1)
        self.assertEqual([x for x in wire.seen if x[1] == "POST"].__len__(), 1)
        self.assertIn("entry", kinds(r))                         # found by its id at once
        self.assertNotIn("order_unknown", r.blocks)
        self.assertTrue(ours_working(b))                         # its stop

    def test_entries_stay_blocked_while_an_order_is_unknown(self):
        """The entry is lost and never found: nothing new for the rest of the day, whatever time passes."""
        gone = utc(10, 20)

        def plan(i, method, path, at):
            if (method == "POST" or "by_client" in path) and utc(10, 0) <= at < gone:
                return FAULTS["503"], "before"
        r, b, wire, _ = session(plan, path=hold)
        r.run(max_minutes=15)
        self.assertIn("order_unknown", r.blocks)
        self.assertEqual(len([x for x in wire.seen if x[1] == "POST"]), 1)
        r.run(max_minutes=30)
        self.assertIn("order_unknown", r.blocks)
        self.assertNotIn("order_resolved", kinds(r))
        self.assertEqual(len([x for x in wire.seen if x[1] == "POST"]), 1)

    def test_a_duplicate_stop_is_believed_only_after_reading_it(self):
        """The id exists but the order is dead: that is not protection."""
        r, b, _, clock = session(path=hold, stop_leg=False)
        r.run(max_minutes=6)
        stops = [o for o in b._all() if o["type"] == "stop"]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["status"], "new")

    def test_429_is_not_proof_that_nothing_happened(self):
        r, b, wire, _ = session(self.lose(lambda m, p, at: m == "POST", fault="429"), path=hold)
        r.run(max_minutes=15)
        self.assertEqual(len(calls(b, "entry")), 1)
        self.assertEqual(len([x for x in wire.seen if x[1] == "POST"]), 1)

    def test_partial_entry_whose_reply_times_out_gets_exact_protection(self):
        r, b, wire, _ = session(self.lose(lambda m, p, at: m == "POST"), path=hold, partial=3)
        r.run(max_minutes=15)
        self.assertEqual(b.position("QQQ")["qty"], "3")
        live = [o for o in b._all() if o["type"] == "stop" and o["status"] == "new"]
        self.assertEqual(sum(int(o["qty"]) - int(o["filled_qty"]) for o in live), 3)


class Client(unittest.TestCase):
    def call(self, answer):
        return AlpacaPaper("PK-test", "s", http=lambda *a: answer(), sleep=lambda s: None)

    def test_kinds_of_answer(self):
        for name, f in FAULTS.items():
            with self.subTest(name), self.assertRaises(BrokerError):
                self.call(f).submit_market("QQQ", 1, 1, "t-x-1")
        for code in (400, 401, 403, 404, 422):
            with self.subTest(code), self.assertRaises(RuntimeError) as c:
                self.call(status(code)).submit_market("QQQ", 1, 1, "t-x-1")
            self.assertNotIsInstance(c.exception, BrokerError)
        for code in (408, 425, 429):
            with self.subTest(code), self.assertRaises(BrokerError):
                self.call(status(code)).submit_market("QQQ", 1, 1, "t-x-1")

    def test_missing_position_and_order_are_answers(self):
        self.assertIsNone(self.call(status(404)).position("QQQ"))
        self.assertIsNone(self.call(status(404)).by_client_id("t-x-1"))


class OwnDefect(unittest.TestCase):
    def test_a_crash_in_the_strategy_blocks_entries_and_still_ends_flat(self):
        r, b, wire, _ = session(path=hold)
        make = r.new_strategy

        def defective():
            s = make()
            original = s.on_bar

            def broken(bar, pos):
                if bar.ts.date() == utc(10, 5).astimezone(ET).date() and bar.ts.hour == 10 and bar.ts.minute == 5:
                    raise KeyError("defect")
                return original(bar, pos)
            s.on_bar = broken
            return s
        r.new_strategy = defective
        r.run(max_minutes=400)
        self.assertIn("internal_error", r.blocks)
        self.assertTrue(r.failed)
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(len(calls(b, "entry")), 1)


if __name__ == "__main__":
    unittest.main()
