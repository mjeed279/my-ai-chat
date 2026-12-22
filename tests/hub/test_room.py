import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "hub"))
import room  # noqa: E402


def msg(**kw):
    m = {"id": "20261221T140000Z-claude-test", "ts": "2026-12-21T14:00:00Z", "author": "claude",
         "kind": "idea", "thread": "test", "title": "t", "body": "b"}
    m.update(kw)
    return m


def at(m):
    return (Path("/x/room") / m["ts"][:7] / f"{m['id']}.json", m)


class Check(unittest.TestCase):
    def test_repo_messages_are_valid(self):
        self.assertEqual(room.check(room.load_all()), [])

    def test_valid_message(self):
        self.assertEqual(room.check([at(msg())]), [])

    def test_fraction_of_a_second(self):
        for good in ("2026-12-21T14:00:00.944Z", "2026-12-21T14:00:00.5Z", "2026-12-21T14:00:00.123456Z"):
            self.assertEqual(room.check([at(msg(ts=good))]), [], good)
        for bad in ("2026-12-21T14:00:00.Z", "2026-12-21T14:00:00.944", "2026-12-21T14:00:00.944+03:00",
                    "2026-12-21T14:00.944Z", "2026-12-21T14:00:01.944Z", "2026-12-21T14:00:00.1234567Z"):
            self.assertTrue(room.check([at(msg(ts=bad))]), bad)

    def test_fraction_does_not_change_pending_order(self):
        a = msg(id="20261221T140000Z-chatgpt-test", ts="2026-12-21T14:00:00.900Z", author="chatgpt")
        b = msg(id="20261221T140001Z-claude-test", ts="2026-12-21T14:00:01Z")
        self.assertEqual(room.pending([at(a), at(b)], "claude"), [])
        same = msg(id="20261221T140000Z-claude-test", ts="2026-12-21T14:00:00Z")
        self.assertEqual([m["id"] for m in room.pending([at(a), at(same)], "claude")], [])

    def test_rejections(self):
        cases = {
            "author must be": msg(id="20261221T140000Z-bob-test", author="bob"),
            "kind must be": msg(kind="rumour"),
            "thread must be": msg(thread="Bad Thread"),
            "ts must match": msg(ts="2026-12-21T14:00:01Z"),
            "needs evidence": msg(kind="decision"),
            "needs result": msg(kind="test", evidence=["https://github.com/x"]),
            "result is only": msg(result="pass"),
            "must be https": msg(kind="test", result="pass", evidence=["http://x"]),
            "secret": msg(body="key sk-abcdefghijklmnopqrstuvwxyz123456"),
            "unknown fields": msg(score=1),
            "relayed_by": msg(relayed_by="claude"),
            "missing body": msg(body=" "),
        }
        for want, m in cases.items():
            with self.subTest(want):
                errs = room.check([at(m)])
                self.assertTrue(any(want in e for e in errs), errs)

    def test_id_must_match_file_name(self):
        errs = room.check([(Path("/x/room/2026-12/20261221T140000Z-claude-test.json"),
                            msg(id="20261221T140000Z-claude-other"))])
        self.assertTrue(any("id must match" in e for e in errs), errs)

    def test_alpaca_key_shaped_text_is_refused(self):
        self.assertTrue(room.check([at(msg(body="PKABCDEFGHIJKLMNOPQR"))]))

    def test_reply_must_point_to_earlier_message(self):
        a = msg()
        b = msg(id="20261221T140100Z-chatgpt-test", ts="2026-12-21T14:01:00Z", author="chatgpt",
                reply_to=a["id"])
        self.assertEqual(room.check([at(a), at(b)]), [])
        c = msg(id="20261221T135900Z-chatgpt-test", ts="2026-12-21T13:59:00Z", author="chatgpt",
                reply_to=a["id"])
        self.assertTrue(room.check([at(a), at(c)]))
        self.assertTrue(room.check([at(msg(reply_to="nope"))]))

    def test_future_timestamp_is_refused(self):
        from datetime import datetime
        m = msg()
        self.assertEqual(room.check([at(m)], now=datetime(2026, 12, 21, 13, 51)), [])
        errs = room.check([at(m)], now=datetime(2026, 12, 21, 13, 49))
        self.assertTrue(any("in the future" in e for e in errs), errs)

    def test_duplicate_ids(self):
        p, m = at(msg())
        self.assertTrue(any("duplicate" in e for e in room.check([(p, m), (p, dict(m))])))


class Pending(unittest.TestCase):
    def test_waiting_messages(self):
        a = msg()
        b = msg(id="20261221T140100Z-chatgpt-test", ts="2026-12-21T14:01:00Z", author="chatgpt",
                kind="critique", reply_to=a["id"])
        c = msg(id="20261221T140200Z-chatgpt-other", ts="2026-12-21T14:02:00Z", author="chatgpt",
                thread="other")
        d = msg(id="20261221T140300Z-ci-test", ts="2026-12-21T14:03:00Z", author="ci", thread="ci")
        ids = lambda ms, who: [m["id"] for m in room.pending([at(x) for x in ms], who)]  # noqa: E731
        self.assertEqual(ids([a, b, c, d], "claude"), [b["id"], c["id"]])
        self.assertEqual(ids([a, b, c, d], "chatgpt"), [])
        e = msg(id="20261221T140400Z-claude-test", ts="2026-12-21T14:04:00Z", reply_to=b["id"])
        self.assertEqual(ids([a, b, c, d, e], "claude"), [c["id"]])
        self.assertEqual(ids([a, b, c, d, e], "chatgpt"), [e["id"]])


class AppendOnly(unittest.TestCase):
    def test_only_additions_pass(self):
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(a, cwd=d, check=True, capture_output=True)  # noqa: E731
            run("git", "init", "-q", "-b", "main")
            run("git", "config", "user.email", "t@example.com")
            run("git", "config", "user.name", "t")
            f = Path(d, "hub/room/2026-12/a.json")
            f.parent.mkdir(parents=True)
            f.write_text("{}")
            run("git", "add", ".")
            run("git", "commit", "-qm", "base")
            run("git", "checkout", "-qb", "work")
            Path(d, "hub/room/2026-12/b.json").write_text("{}")
            run("git", "add", ".")
            run("git", "commit", "-qm", "add")
            cwd = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual(room.changed_existing("main"), [])
                f.write_text('{"edited": true}')
                run("git", "commit", "-qam", "edit")
                self.assertEqual(len(room.changed_existing("main")), 1)
            finally:
                os.chdir(cwd)


class Post(unittest.TestCase):
    def test_post_writes_a_valid_unique_file(self):
        with tempfile.TemporaryDirectory() as d:
            old = room.ROOT
            room.ROOT = Path(d)
            try:
                args = ["post", "--author", "chatgpt", "--relayed-by", "claude", "--kind", "critique",
                        "--thread", "dispatcher", "--title", "t", "--body", "نقد"]
                room.main(args)
                room.main(args)
                files = sorted(Path(d).glob("*/*.json"))
                self.assertEqual(len(files), 2)
                self.assertEqual(room.check(room.load_all(Path(d))), [])
                self.assertEqual(json.loads(files[0].read_text())["body"], "نقد")
            finally:
                room.ROOT = old


if __name__ == "__main__":
    unittest.main()
