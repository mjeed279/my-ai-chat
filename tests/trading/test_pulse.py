"""The heartbeat of the runner and the closer (trading/pulse.py): simulated GitHub, no network."""

import contextlib
import io
import json
import threading
import time
import unittest
import urllib.error

from trading import pulse
from trading.pulse import Pulse

ENV = {"GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "77", "GITHUB_TOKEN": "secret-token"}


class Clock:
    def __init__(self, t=1_798_120_800.0):         # 2026-12-24T14:00:00Z
        self.t, self.naps = t, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.naps.append(s)
        self.t += s


def make(answer=201, env=ENV, clock=None):
    clock, sent = clock or Clock(), []

    def post(url, headers, body):
        sent.append((url, headers, json.loads(body)))
        if isinstance(answer, Exception):
            raise answer
        return answer
    return Pulse("paper-trading", env, post, clock, clock.sleep), clock, sent


class PulseTest(unittest.TestCase):
    def test_a_heartbeat_holds_a_word_a_time_and_nothing_else(self):
        p, _, sent = make()
        self.assertTrue(p.beat())
        url, headers, body = sent[0]
        self.assertEqual(url, "https://api.github.com/repos/o/r/statuses/" + "a" * 40)
        self.assertEqual(body, {"state": "success", "context": "pulse/paper-trading/77", "description": "alive 2026-12-24T14:00:00Z"})
        self.assertEqual(headers["Authorization"], "Bearer secret-token")

    def test_a_loop_that_no_longer_turns_is_reported_although_the_thread_lives(self):
        p, clock, _ = make()
        clock.t += pulse.STUCK
        self.assertTrue(p.status()["description"].startswith("alive"))
        clock.t += 1
        self.assertEqual(p.status()["description"], "stuck 2026-12-24T14:00:00Z")
        p.touch()
        self.assertEqual(p.status()["description"], "alive 2026-12-24T14:05:01Z")

    def test_a_long_wait_is_exact_and_not_a_hang(self):
        p, clock, _ = make()
        seen, real = [], clock.sleep

        def nap(s):
            real(s)
            seen.append(p.status()["description"].split()[0])
        p.sleep_fn = nap
        p.sleep(3605)                              # waiting for the open
        self.assertEqual((sum(clock.naps), max(clock.naps), set(seen)), (3605, pulse.SLICE, {"alive"}))
        p.sleep(-1)                                # time.sleep would raise
        self.assertEqual(clock.naps[-1], 0)

    def test_no_failure_reaches_the_caller_and_the_token_is_never_printed(self):
        for answer in (500, OSError("secret-token"), urllib.error.HTTPError("u", 403, "secret-token", {}, None), ValueError("x")):
            p, _, sent = make(answer)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertFalse(p.beat())
                self.assertFalse(p.beat())
            self.assertEqual(len(sent), 2)
            self.assertEqual(err.getvalue().count("\n"), 1)            # told once, not every three minutes
            self.assertNotIn("secret", err.getvalue())

    def test_outside_github_or_with_a_strange_value_it_does_nothing(self):
        for bad in ({}, {**ENV, "GITHUB_TOKEN": ""}, {**ENV, "GITHUB_REPOSITORY": "o/r/../x"}, {**ENV, "GITHUB_SHA": "main"}, {**ENV, "GITHUB_RUN_ID": "7/8"}):
            p, _, sent = make(env=bad)
            before = threading.active_count()
            p.start()
            self.assertEqual((p.beat(), sent, threading.active_count()), (False, [], before))

    def test_a_hanging_github_never_holds_up_the_loop(self):
        asked, release = threading.Event(), threading.Event()

        def post(*a):
            asked.set()
            release.wait(30)
            return 201
        p = Pulse("paper-closer", ENV, post)
        try:
            t = time.monotonic()
            p.start()
            self.assertTrue(asked.wait(10))
            p.touch()
            p.sleep(0)
            p.stop()
            self.assertLess(time.monotonic() - t, 5)
            thread = next(x for x in threading.enumerate() if x.name == "pulse")
            self.assertTrue(thread.daemon)         # cannot keep the job alive either
        finally:
            release.set()

    def test_the_thread_goes_on_after_a_failure(self):
        done, n = threading.Event(), []

        def post(*a):
            n.append(1)
            if len(n) == 3:
                done.set()
            raise OSError("down")
        p, old = Pulse("paper-trading", ENV, post), pulse.EVERY
        pulse.EVERY = 0.01
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                p.start()
                self.assertTrue(done.wait(10))
        finally:
            p.stop()
            pulse.EVERY = old

    def test_the_token_does_not_follow_a_redirect(self):
        self.assertIsNone(pulse._NoRedirect().redirect_request(None, None, 307, "", {}, "https://elsewhere.example/"))


if __name__ == "__main__":
    unittest.main()
