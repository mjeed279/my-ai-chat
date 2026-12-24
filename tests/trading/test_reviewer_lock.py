"""ChatGPT's research review batch R-REV-05 and 06 (2026-12-23): a lock nobody can write alone,
and one judgement per registration wherever it runs. Written before the fix."""
import json
import os
import tempfile
import unittest
from unittest import mock

from trading import inplay as I
from trading import inplay_run as R

FEES = I.Fees([("2000-01-01", 27.8)], [("2000-01-01", .000166)], "2099-12-31")


class Reviewer(unittest.TestCase):
    def test_r_rev_05_an_invented_reviewer_is_refused(self):
        for who in ("nobody", "chatgpt"):
            with self.subTest(who), tempfile.TemporaryDirectory() as t:
                for p in R.FROZEN:
                    os.makedirs(os.path.dirname(os.path.join(t, p)), exist_ok=True)
                    with open(os.path.join(t, p), "w") as f:
                        f.write("{}")
                with open(os.path.join(t, "trading", "prereg", "stocks-in-play.lock.json"), "w") as f:
                    json.dump({"developer": "claude", "review": {"by": who, "agrees": True, "evidence": "https://example.com/approved"},
                               "sha256": {p: R.digest(os.path.join(t, p)) for p in R.FROZEN}}, f)
                with self.assertRaises(R.NotLocked):
                    R.locked(t)

    def test_r_rev_06_no_direct_call_before_the_lock(self):
        with self.assertRaises(R.NotLocked):
            R.judge({}, [])
        with self.assertRaises(R.NotLocked):
            R.stretch(None, ["2024-01-02"], "B", None, FEES, busy=lambda: False)

    def test_r_rev_06_once_even_in_a_new_environment(self):
        """The lock is valid, the result file was deleted, each call is a fresh machine."""
        server = set()

        def create(token, ref, sha):
            new = ref not in server
            server.add(ref)
            return 201 if new else 422
        env = {"GITHUB_REPOSITORY": "mjeed279/my-ai-chat", "GITHUB_TOKEN": "t", "GITHUB_SHA": "a" * 40}
        with tempfile.TemporaryDirectory() as t, mock.patch.object(R, "locked", lambda *a: {"names": {}}), mock.patch.object(R, "join", lambda *a: {}), \
                mock.patch.object(R, "ready", lambda *a: None), mock.patch.object(R, "digest_of", lambda x: ""), \
                mock.patch.dict(os.environ, env), mock.patch("trading.gate.create_ref", create, create=True) if os.path.exists(os.path.join(R.ROOT, "trading", "gate.py")) else mock.patch.dict({}):
            done = 0
            for i in range(3):
                try:
                    R.main(["judge", "--out", os.path.join(t, f"{i}.json")])
                    done += 1
                except SystemExit:
                    pass
            self.assertEqual(done, 1)

    def test_an_unclear_answer_is_a_refusal(self):
        from trading import gate as G
        env = {"GITHUB_REPOSITORY": "mjeed279/my-ai-chat", "GITHUB_TOKEN": "t", "GITHUB_SHA": "a" * 40}
        with mock.patch.dict(os.environ, env):
            for code in (200, 403, 404, 422, 500):
                with mock.patch.object(G, "create_ref", lambda *a, c=code: c), self.assertRaises(G.NotLocked):
                    G.claim("x")
            with mock.patch.object(G, "create_ref", side_effect=TimeoutError), self.assertRaises(G.NotLocked):
                G.claim("x")
        for other in ("o/r", "mjeed279/my-ai-chat-copy", "MJEED279/other", ""):     # E4 review: no other repository's tag
            with mock.patch.dict(os.environ, {**env, "GITHUB_REPOSITORY": other}), mock.patch.object(G, "create_ref", lambda *a: 201), self.assertRaises(G.NotLocked):
                G.claim("x")
        asked = []

        def web(q, timeout):
            asked.append(q.full_url)
            raise TimeoutError
        with mock.patch.dict(os.environ, env), mock.patch("urllib.request.urlopen", web), self.assertRaises(G.NotLocked):
            G.claim("x")
        self.assertEqual(asked, ["https://api.github.com/repos/mjeed279/my-ai-chat/git/refs"])
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}), self.assertRaises(G.NotLocked):
            G.claim("x")


if __name__ == "__main__":
    unittest.main()
