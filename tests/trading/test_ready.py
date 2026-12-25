"""What must be proved before an entry, and what an answer that is none is worth (ChatGPT's review of 2026-12-25)."""
import unittest
from datetime import timedelta

from tests.trading.test_network_faults import session
from tests.trading.test_paper import calls, hold, kinds, make, utc
from trading import paper


class Ready(unittest.TestCase):
    """Entry only when the closer itself said lately that it works; not "a minute ago nobody complained"."""

    def day(self, answer):
        r, b, _, clock = session(path=hold)
        asked = []
        r.closer_fn = lambda: (asked.append(clock.now()), answer(clock.now()))[1]
        r.run(max_minutes=20)
        return r, b, asked

    def reasons(self, r):
        return [e.get("reason") for e in r.events if e["kind"] == "reject"]

    def test_the_heartbeat_is_young_at_the_moment_of_the_entry(self):
        r, b, asked = self.day(lambda now: now - timedelta(seconds=20))
        self.assertEqual(len(calls(b, "entry")), 1)
        for age in (paper.CLOSER_PULSE_S, 200, 3600):
            r, b, asked = self.day(lambda now, age=age: now - timedelta(seconds=age))
            self.assertEqual((calls(b, "entry"), set(self.reasons(r))), ([], {"closer_not_proven"}), age)

    def test_an_answer_from_the_future_or_none_at_all_is_no_proof(self):
        def silent(now):
            raise RuntimeError("GET -> 502")
        for answer in (lambda now: now + timedelta(minutes=5), lambda now: False, silent):
            r, b, _ = self.day(answer)
            self.assertEqual(calls(b, "entry"), [])

    def test_github_falls_silent_just_before_the_entry(self):
        """The rule of three minutes forgives it for the session, but not for an entry."""
        last = utc(9, 57)

        def answer(now):
            if now > last:
                raise RuntimeError("GET -> 502")
            return now
        r, b, asked = self.day(answer)
        self.assertEqual(calls(b, "entry"), [])

    def test_an_entry_does_not_leave_late_because_github_was_slow(self):
        """The proof was asked for after the time had been checked: the entry left at 10:00:57 and the log said 2 s."""
        for wait, sent in ((0, 1), (20, 1), (55, 0)):
            r, b, clock, _ = make(utc(9, 40), today_path=hold)
            real = r.closer_ready

            def github(clock=clock, wait=wait):
                if clock.now() >= utc(10, 0):
                    clock.sleep(wait)
                return clock.now() - timedelta(seconds=20)

            def ready(r=r, clock=clock, real=real):
                r.closer_beat = clock.now() - timedelta(seconds=80)
                return real()
            r.closer_fn, r.closer_ready = github, ready
            r.run(max_minutes=25)
            first = [c for c in calls(b, "entry") if c[1] < utc(10, 5)]
            self.assertEqual(len(first), sent, wait)
            if sent:
                self.assertAlmostEqual(next(e["late_s"] for e in r.events if e["kind"] == "entry"), wait + 2, delta=3)
            else:
                self.assertIn("stale_live", [e.get("reason") for e in r.events])

    def test_an_old_one_is_asked_for_once_more(self):
        """It died at 9:50 and another one took over: the look right before the entry finds that one."""
        r, b, _, clock = session(path=hold)
        r.closer_beat, r.closer_fn = clock.now() - timedelta(minutes=5), lambda: clock.now() - timedelta(seconds=3)
        self.assertTrue(r.closer_ready())
        self.assertEqual(r.closer_beat, clock.now() - timedelta(seconds=3))


class Answers(unittest.TestCase):
    def broker(self, *answers):
        rows, seen = list(answers), []

        def http(method, url, headers, body=None):
            seen.append((method, url.split("/v2/")[1].split("?")[0]))
            return rows.pop(0) if len(rows) > 1 else rows[0]
        return paper.AlpacaPaper("PK-test", "s", http=http, sleep=lambda s: None), seen

    def test_an_answer_to_something_else_is_asked_for_again_and_counts_as_lost(self):
        for path, call, good in (("position", lambda b: b.position("QQQ"), {"qty": "5"}), ("orders", lambda b: b.orders("QQQ", "x"), []), ("fills", lambda b: b.executions("QQQ", "x"), []),
                                 ("order", lambda b: b.order("1"), {"id": "1", "status": "new"}), ("clock", lambda b: b.clock(), {"is_open": True, "next_open": "a", "next_close": "b"})):
            for bad in ({"oops": 1}, None, "x"):
                with self.subTest(path=path, bad=bad):
                    b, seen = self.broker((200, bad), (200, bad), (200, good))
                    call(b)
                    self.assertEqual((len(seen), sum(b.lame)), (3, 2))
                    self.assertIn("without an answer", b.slow())        # two such answers: no entry with this broker
        b, seen = self.broker((404, {"message": "position does not exist"}))
        self.assertEqual((b.position("QQQ"), sum(b.lame)), (None, 0))   # a no is an answer

    def test_a_stop_whose_answer_and_whose_search_are_lost_is_sent_again_with_the_same_id(self):
        o = {"id": "1", "status": "new", "client_order_id": "c", "symbol": "QQQ", "side": "sell", "qty": "5"}
        b, seen = self.broker((200, {"oops": 1}), *[(200, {"oops": 1})] * 3, (200, o))
        self.assertEqual(b.submit_stop("QQQ", 5, -1, 99.0, "c")["id"], "1")
        self.assertEqual([m for m, _ in seen], ["POST", "GET", "GET", "GET", "POST"])

    def test_an_entry_is_never_sent_again(self):
        b, seen = self.broker((200, {"oops": 1}))
        with self.assertRaises(paper.BrokerError):
            b.submit_entry("QQQ", 5, 1, 99.0, "c")
        self.assertEqual([m for m, _ in seen].count("POST"), 1)


if __name__ == "__main__":
    unittest.main()
