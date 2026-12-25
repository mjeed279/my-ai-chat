"""The reviewer's closing batch for PR #129: scenarios REV-01 to REV-12 (ChatGPT, 2026-12-23).

The scenarios and the expected results are the reviewer's. The code is Claude's transcription of
them; the reviewer checks that it says the same. No real broker, no keys, no skips.
"""
import copy
import io
import json
import os
import re
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from unittest import mock

from tests.trading import test_paper as P
from tests.trading.test_network_faults import FAULTS, Killed, Wire, tape
from tests.trading.test_paper import CFG, ET, Clock, FakeAlpaca, breakout, calls, hold, iso, kinds, utc
from trading import exposure, paper, run_journal
from trading.paper import AlpacaPaper, BrokerError, Runner, settle_with_broker

TEN = {**CFG, "max_notional": 1050}                    # the fixed strategy then buys exactly 10 shares
ENTRY = "t-e-202601200959L"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def world(plan=None, start=utc(9, 55), path=hold, fake=None, **kw):
    """The runner on the simulated Alpaca, through the real client."""
    data = tape(path)
    clock = fake.c if fake else Clock(start)
    fake = fake or FakeAlpaca(clock, data, **kw)
    wire = Wire(fake, plan)
    lines = []

    def bars(sym, s, e):
        lo, hi = s.astimezone(ET).replace(tzinfo=None), e.astimezone(ET).replace(tzinfo=None)
        return [b for b in data if lo <= b.ts and b.ts + timedelta(minutes=1) <= hi]
    r = Runner(TEN, AlpacaPaper("PK-test", "s", http=wire, sleep=clock.sleep), bars, now_fn=clock.now, sleep_fn=clock.sleep, log=lines.append)
    r.lines = lines
    return r, fake, wire, clock


def qty(b):
    return int((b.position("QQQ") or {"qty": 0})["qty"])


def ours_sold(b):
    return sum(int(o["filled_qty"]) for o in b._all() if o["side"] == "sell" and not o["client_order_id"].startswith("other"))


def approved(r):
    """What the project counts as a session that proved its safety."""
    return not r.failed and "protection_unknown" not in r.blocks and "unprotected_time" not in r.blocks


class Evidence(unittest.TestCase):
    """Group 1: complete evidence."""
    T = "2026-01-20T15:00:%09.6fZ"

    def at(self, s):
        return exposure.ts(self.T % s)

    def bare_position(self, seconds):
        """Ten shares bought at second 1, no stop at all, sold ``seconds`` later."""
        o = lambda i, cid, side, t: {"id": i, "client_order_id": cid, "side": side, "type": "market", "qty": "10", "filled_qty": "10", "status": "filled",  # noqa: E731
                                     "submitted_at": self.T % 0, "created_at": self.T % 0, "filled_at": self.T % t, "updated_at": self.T % t, "legs": None}
        orders = [o("1", "t-e-1", "buy", 1), o("2", "t-x-1-0", "sell", 1 + seconds)]
        return orders, {"1": [(self.at(1), 10.0)], "2": [(self.at(1 + seconds), -10.0)]}

    def test_rev_01_a_whole_position_is_missing_from_the_order_list(self):
        orders, ex = self.bare_position(12)
        self.assertEqual(exposure.report(orders, "t", self.at(50), (), ex)["status"], "breach")
        got = exposure.report([], "t", self.at(50), (), ex)
        self.assertIn(got["status"], ("unknown", "breach"), got)

    def test_rev_01_in_the_runner(self):
        """A bare position of an earlier process: its orders are gone from the list, its executions are not."""
        r, b, _, clock = world(start=utc(10, 15), path=P.quiet)
        for cid, side, t in (("t-e-x", "buy", utc(9, 45)), ("t-x-x-0", "sell", utc(9, 45, 12))):
            b._add(dict(client_order_id=cid, side=side, type="market", qty="10", filled_qty="10", filled_avg_price="100", status="filled",
                        submitted_at=iso(t), filled_at=iso(t), updated_at=iso(t)))
        real = b.orders
        b.orders = lambda *a: [o for o in real(*a) if not o["client_order_id"].startswith("t-")]
        r.run(max_minutes=10)
        self.assertFalse(approved(r), kinds(r))

    def test_rev_02_history_that_is_empty_but_readable(self):
        r, b, _, clock = world(path=breakout)
        r.run(max_minutes=80)
        self.assertEqual((len([e for e in r.events if e["kind"] == "entry"]), qty(b)), (1, 0))      # a confirmed entry, flat again
        self.assertTrue(approved(r))
        b.orders = lambda *a: []
        b.executions = lambda *a: {}
        r.run(max_minutes=10)
        self.assertFalse(approved(r), "the runner logged an entry that the broker's history does not know")

    def test_rev_03_the_limit_of_five_seconds(self):
        for seconds, want in ((4.999, "ok"), (5.0, "ok"), (5.001, "breach")):
            with self.subTest(seconds):
                orders, ex = self.bare_position(seconds)
                self.assertEqual(exposure.report(orders, "t", self.at(50), (), ex)["status"], want)

    def test_rev_04_reading_fails_for_a_while(self):
        for complete in (True, False):
            with self.subTest(complete=complete):
                r, b, _, clock = world()
                r.run(max_minutes=10)
                self.assertEqual((qty(b), dict(r.blocks)), (10, {}))
                orders, executions, t0 = b.orders, b.executions, clock.now()
                down = lambda: clock.now() < t0 + timedelta(seconds=70)           # noqa: E731

                def read(*a):
                    if down():
                        raise RuntimeError("GET /v2/orders -> 503: simulated")
                    return orders(*a)
                b.orders = read
                if not complete:
                    b.executions = lambda *a: {}
                    r._executions = None
                seen, minute = [], r.minute
                r.minute = lambda: (minute(), seen.append((down(), bool(r.blocks))))[0]
                r.run(max_minutes=10)
                self.assertTrue([x for x in seen if x[0]])
                self.assertTrue(all(blocked for was_down, blocked in seen if was_down))      # no entry while nobody knows
                if complete:
                    self.assertEqual(dict(r.blocks), {})
                    self.assertTrue(approved(r))
                else:
                    self.assertIn("protection_unknown", r.blocks)
                    self.assertTrue(r.failed)
                self.assertEqual(len(calls(b, "entry")), 1)
                b.executions = executions


class Matching(unittest.TestCase):
    """Group 2: orders and what really happened to them."""

    def test_rev_05_part_of_the_stop_fills_while_it_is_cancelled(self):
        hit = []

        def plan(i, method, path, at):
            if method == "DELETE" and not hit:
                hit.append(i)
                return FAULTS["timeout"], "after"
        r, b, wire, _ = world(plan, path=breakout)
        cancel, done = b.cancel, []

        def fills_first(oid):
            o = b.order(oid)
            if o["type"] == "stop" and not done:
                done.append(oid)
                b._fill(o, 4, 100.2)
            cancel(oid)
        b.cancel = fills_first
        r.run(max_minutes=80)
        self.assertTrue(hit and done)
        self.assertEqual(sum(c[2] for c in calls(b, "exit")), 6)
        self.assertEqual((ours_sold(b), qty(b)), (10, 0))
        self.assertGreaterEqual(min(q for _, q in wire.signs), 0)

    def test_rev_06_the_exit_is_filled_but_its_answer_is_lost_and_the_first_reads_are_old(self):
        r, b, wire, _ = world(path=breakout)
        old, real = {}, {n: getattr(b, n) for n in ("orders", "position", "by_client_id", "submit_market")}
        accepted = []

        def submit(*a):
            before = (copy.deepcopy(b.orders_), copy.deepcopy(real["position"]("QQQ")))
            o = real["submit_market"](*a)
            accepted.append(a[-1])
            old.update(orders=before[0], position=before[1], by_client_id=None)
            raise BrokerError("the answer is lost")
        b.submit_market = submit

        def stale(name):
            return lambda *a: old.pop(name) if name in old else real[name](*a)
        for name in ("orders", "position", "by_client_id"):
            setattr(b, name, stale(name))
        answer = wire.answer

        def lossy(method, path, body):
            try:
                return answer(method, path, body)
            except (BrokerError, IndexError, ValueError):
                raise TimeoutError("timed out") from None
        wire.answer = lossy
        r.run(max_minutes=80)
        self.assertEqual(len(accepted), 1)                                        # one exit reached the book
        self.assertEqual((ours_sold(b), qty(b)), (10, 0))
        self.assertGreaterEqual(min(q for _, q in wire.signs), 0)
        exit_at = [i for i, (_, m, p, _) in enumerate(wire.seen) if m == "POST"][1:]           # [0] is the entry
        for a, z in zip(exit_at, exit_at[1:]):
            self.assertTrue([1 for x in wire.seen[a + 1:z] if x[1] == "GET" and "by_client" in x[2]], "sent again without asking first")

    def test_rev_07_a_stop_that_is_not_confirmed(self):
        for lie in ({"status": "pending_new"}, {"status": "pending_cancel"}, {"qty": "9"}, None):
            with self.subTest(lie=lie):
                r, b, _, clock = world(stop_leg=False)
                order, orders = b.order, b.orders

                def told(o):
                    return {**o, **lie} if lie and o["type"] == "stop" and o["status"] in ("new", "canceled") and o["status"] != "canceled" else o
                b.order = lambda oid: told(order(oid)) if lie else order(oid)
                b.orders = lambda *a: [told(o) for o in orders(*a)]
                real = r.ensure_protection
                said = []
                r.ensure_protection = lambda bk, *a: said.append((bk.qty, real(bk, *a))) or said[-1][1]
                r.run(max_minutes=8)
                held = [ok for q, ok in said if q]
                self.assertTrue(held)
                if lie:
                    self.assertNotIn("protection_restored", kinds(r))
                    self.assertNotIn(True, held)
                else:                                                             # the same path with a real stop
                    self.assertIn("protection_restored", kinds(r))
                    self.assertIn(True, held)

    def test_rev_08_somebody_else_trades_the_same_symbol(self):
        """They buy 5 in two parts around our position; the order list is half a minute behind."""
        for provable in (True, False):
            with self.subTest(provable=provable):
                r, b, wire, clock = world(path=breakout)
                r.run(max_minutes=10)
                self.assertEqual(qty(b), 10)
                o = b._add(dict(client_order_id="other-1", side="buy", type="market", qty="5", filled_qty="0", status="new"))
                b._fill(o, 2, 100.7)
                past, orders, executions = [], b.orders, b.executions

                def late(*a):
                    past.append((clock.now(), copy.deepcopy(orders(*a))))
                    old = [x for t, x in past if t <= clock.now() - timedelta(seconds=30)]
                    return old[-1] if old else past[0][1]
                b.orders = late
                if not provable:
                    b.executions = lambda *a: {k: v for k, v in executions(*a).items() if k != o["id"]}
                r.run(max_minutes=5)
                b._fill(o, 3, 100.7)
                r.run(max_minutes=100)
                self.assertGreaterEqual(qty(b), 5, "shares of the other trader were sold")
                self.assertLessEqual(ours_sold(b), 10)
                self.assertGreaterEqual(min(q for _, q in wire.signs), 0)
                self.assertTrue(r.blocks)
                self.assertTrue([e for e in r.events if e["kind"] == "entries_blocked"])
                self.assertEqual(len(calls(b, "entry")), 1)


class Recovery(unittest.TestCase):
    """Group 3: the journal."""
    day = date(2026, 1, 20)
    a, b = "t-e-202601191459L", "t-e-202601191529S"

    def archive(self, files):
        """{run number: {name in the zip: text}}; every run reached the trading step."""
        def get(url, token):
            if "/workflows/" in url:
                return json.dumps({"total_count": len(files), "workflow_runs": [{"id": i, "status": "completed", "display_title": "run", "created_at": f"2026-01-19T{10 + i}:00:00Z"} for i in files]}).encode()
            if url.endswith("/artifacts"):
                i = int(url.split("/runs/")[1].split("/")[0])
                return json.dumps({"artifacts": [{"id": i, "name": f"paper-log-{i}", "expired": False}]}).encode()
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                for name, text in files[int(url.split("/artifacts/")[1].split("/")[0])].items():
                    z.writestr(name, text)
            return out.getvalue()
        return lambda day=self.day: run_journal.unresolved("o/r", "t", "99", day, get=get)

    def line(self, kind, cid=None):
        return json.dumps({"kind": kind, **({"order": cid} if cid else {})}) + "\n"

    def test_rev_09_the_archive_exists_and_is_empty(self):
        for content in ({}, {"paper-log.jsonl": ""}, {"paper-log.jsonl": "\n \n"}, {"readme.txt": "hello"}):
            with self.subTest(content=content):
                with self.assertRaises(run_journal.Broken):
                    self.archive({1: content})()
                r, b, _, _ = world()
                r.earlier_fn, r.earlier_read = self.archive({1: content}), False
                r.run(max_minutes=20)
                self.assertIn("earlier_run_unknown", r.blocks)
                self.assertEqual(calls(b, "entry"), [])

    def test_rev_10_killed_between_the_two_carried_orders(self):
        lost = {"paper-log.jsonl": self.line("entry_sending", self.a) + self.line("entry_sending", self.b)}
        half = {"paper-log.jsonl": self.line("order_carried", self.a)}
        self.assertEqual(self.archive({1: lost, 2: half})(), {self.a, self.b})

        r, *_ = world()                                                           # the same with the real runner
        r.earlier_fn, r.earlier_read, keep = self.archive({1: lost}), False, r.log_fn

        def dies(line):
            keep(line)
            if json.loads(line)["kind"] == "order_carried":
                raise Killed()
        r.log_fn = dies
        with self.assertRaises(Killed):
            r.run(max_minutes=5)
        text = "\n".join(r.lines) + "\n"
        self.assertEqual((text.count("order_carried"), text.count("journal_read")), (1, 0))
        self.assertEqual(self.archive({1: lost, 2: {"paper-log.jsonl": text}})(), {self.a, self.b})

    def resume(self, prepare, plan=None):
        r, b, wire, _ = world(start=utc(9, 40))
        r.earlier_fn = lambda day: {self.a}
        prepare(b)
        wire.plan = plan
        ok = settle_with_broker(r)
        log = "".join(x + "\n" for x in r.lines)
        before = {"paper-log.jsonl": self.line("entry_sending", self.a)}
        return ok, self.archive({1: before, 2: {"paper-log.jsonl": log}}) if log else self.archive({1: before})

    def still_blocked(self, ok, read):
        self.assertFalse(ok)
        try:
            self.assertIn(self.a, read())
        except run_journal.Broken as e:
            self.assertIn(self.a, e.known)

    def test_rev_11_resume_finds_a_standing_order(self):
        self.still_blocked(*self.resume(lambda b: b._add(dict(client_order_id=self.a, side="buy", type="market", qty="10", filled_qty="0", status="new"))))

    def test_rev_11_resume_finds_a_position_that_does_not_match(self):
        self.still_blocked(*self.resume(lambda b: b._add(dict(client_order_id="other-9", side="buy", type="market", qty="7", filled_qty="7", filled_avg_price="100",
                                                              status="filled", filled_at=iso(utc(9, 35))))))

    def test_rev_11_resume_gets_an_incomplete_answer(self):
        wrong = {"id": "9", "client_order_id": "t-e-somebody", "status": "filled", "symbol": "QQQ", "side": "buy", "qty": "1", "filled_qty": "1"}
        for name, fault in (("no status", lambda: (200, {"id": "9", "client_order_id": self.a})), ("empty", FAULTS["empty"]), ("wrong shape", FAULTS["wrong_shape"]),
                            ("another order", lambda: (200, wrong))):
            with self.subTest(name):
                self.still_blocked(*self.resume(lambda b: None, lambda i, m, p, at: (fault, "before") if "by_client" in p else None))


class Locked(unittest.TestCase):
    """Group 4: the settings."""

    def test_rev_12_replace_cannot_be_started(self):
        sent = []

        def http(*a, **k):
            sent.append(a)
            raise AssertionError("a request was sent")
        env = {"ALPACA_PAPER_KEY_ID": "PK-test", "ALPACA_PAPER_SECRET": "s", "MYAI_LOG_KEY": "a-key-for-tests-only-0123456789abcdef"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, env), mock.patch("urllib.request.urlopen", http), \
                mock.patch.object(paper, "_http", http), mock.patch.object(paper, "_order_http", http):
            for mode in ("replace", "Replace", " replace", True, None, "bracket"):
                for action in ("run", "flatten", "resume", "broker-check"):
                    with self.subTest(mode=mode, action=action):
                        p = os.path.join(d, "c.json")
                        with open(p, "w", encoding="utf-8") as f:
                            json.dump({**TEN, "exit_mode": mode}, f)
                        with self.assertRaises(SystemExit) as c:
                            paper.main(["--config", p, "--action", action, "--log", os.path.join(d, "log")])
                        self.assertNotIn(c.exception.code, (0, None))
            with self.assertRaises(SystemExit) as c, mock.patch("sys.stderr", io.StringIO()):
                paper.main(["--exit-mode", "replace", "--log", os.path.join(d, "log")])
            self.assertNotEqual(c.exception.code, 0)
        self.assertEqual(sent, [])

    def test_rev_12_the_production_inputs_offer_no_way_to_it(self):
        with open(os.path.join(ROOT, "trading", "paper.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f).get("exit_mode", "cancel"), "cancel")
        with open(os.path.join(ROOT, ".github", "workflows", "paper-trading.yml"), encoding="utf-8") as f:
            text = f.read()
        self.assertNotRegex(text.lower(), r"exit.?mode|replace")
        self.assertEqual(set(re.findall(r"inputs\.(\w+)", text)), {"action"})
        self.assertIn("--config trading/paper.json", text)


if __name__ == "__main__":
    unittest.main()
