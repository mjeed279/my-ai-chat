"""Dispatcher: lease contention, renewal, fencing generation, attempts, checkpoints.
No model is called; quota exhaustion is simulated by an agent releasing with reason quota,
and a vanished agent by moving the clock past its lease."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "hub"))
import dispatch as d  # noqa: E402

T0 = datetime(2026, 12, 21, 15, 0, 0)
SHA = "a" * 40
TASK = {"id": "t1", "title": "x", "kind": "code", "tier": "strong", "prefer": "chatgpt",
        "files": ["trading/strategies/orb.py"], "max_attempts": 2}


def ts(dt):
    return dt.strftime(d.FMT)


def lease(**kw):
    x = {"task": "t1", "agent": "claude", "generation": 1, "attempt": 1, "status": "held",
         "expires": ts(T0 + timedelta(hours=1))}
    x.update(kw)
    return x


def cp(remaining="finish tests"):
    return {"sha": SHA, "tests": ["python -m unittest tests/trading"], "remaining": remaining}


def ok(base, head, now=T0, task=TASK):
    return d.transition(base, head, task, now)


class Claim(unittest.TestCase):
    def test_first_claim(self):
        self.assertEqual(ok(None, lease()), [])
        self.assertTrue(ok(None, lease(generation=2)))
        self.assertTrue(ok(None, lease(expires=ts(T0 + timedelta(hours=3)))), "lease too long")
        self.assertTrue(ok(None, lease(expires=ts(T0))), "already expired")

    def test_contention_on_a_live_lease_is_refused(self):
        held = lease()
        rival = lease(agent="chatgpt", generation=2, attempt=2,
                      previous={"agent": "claude", "reason": "timeout", "checkpoint": None})
        errs = ok(held, rival, now=T0 + timedelta(minutes=30))
        self.assertTrue(any("held by claude" in e for e in errs), errs)

    def test_takeover_after_timeout_bumps_generation_and_records_timeout_not_quota(self):
        later = T0 + timedelta(hours=1, minutes=1)
        prev = {"agent": "claude", "reason": "timeout", "checkpoint": None}
        good = lease(agent="chatgpt", generation=2, attempt=2, previous=prev,
                     expires=ts(later + timedelta(hours=1)))
        self.assertEqual(ok(lease(), good, now=later), [])
        self.assertTrue(ok(lease(), dict(good, generation=1), now=later), "generation must bump")
        quota = dict(good, previous=dict(prev, reason="quota"))
        self.assertTrue(any("timeout" in e for e in ok(lease(), quota, now=later)),
                        "a timeout must not be recorded as quota")

    def test_takeover_after_quota_release_keeps_checkpoint(self):
        rel = lease(status="released", reason="quota", checkpoint=cp())
        prev = {"agent": "claude", "reason": "quota", "checkpoint": cp()}
        head = lease(agent="chatgpt", generation=2, attempt=2, previous=prev)
        self.assertEqual(ok(rel, head), [], "a released task is claimable at once")
        lost = dict(head, previous=dict(prev, checkpoint=None))
        self.assertTrue(ok(rel, lost), "the checkpoint must carry over")

    def test_attempts_are_capped(self):
        rel = lease(generation=2, attempt=2, status="released", reason="gave_up", checkpoint=cp())
        head = lease(agent="chatgpt", generation=3, attempt=3,
                     previous={"agent": "claude", "reason": "gave_up", "checkpoint": cp()})
        self.assertTrue(any("attempts" in e for e in ok(rel, head)))


class Holder(unittest.TestCase):
    def test_renew_before_expiry_only(self):
        renewed = lease(expires=ts(T0 + timedelta(hours=2, minutes=30)))
        self.assertEqual(ok(lease(), renewed, now=T0 + timedelta(minutes=50)), [])
        errs = ok(lease(), renewed, now=T0 + timedelta(hours=1, minutes=5))
        self.assertTrue(any("expired" in e for e in errs), errs)

    def test_release_and_done_need_a_checkpoint(self):
        self.assertTrue(ok(lease(), lease(status="released", reason="quota")))
        self.assertTrue(ok(lease(), lease(status="released", checkpoint=cp())), "needs a reason")
        self.assertEqual(ok(lease(), lease(status="released", reason="quota", checkpoint=cp())), [])
        self.assertTrue(ok(lease(), lease(status="done", checkpoint=dict(cp(), tests=[]))))
        self.assertTrue(ok(lease(), lease(status="done", checkpoint=dict(cp(), sha="main"))))
        self.assertEqual(ok(lease(), lease(status="done", checkpoint=cp(""))), [])

    def test_stale_agent_returning_after_takeover_is_refused(self):
        later = T0 + timedelta(hours=1, minutes=1)
        taken = lease(agent="chatgpt", generation=2, attempt=2,
                      previous={"agent": "claude", "reason": "timeout", "checkpoint": None},
                      expires=ts(later + timedelta(hours=1)))
        # Claude comes back with its old generation-1 lease and tries to finish.
        old_done = lease(status="done", checkpoint=cp())
        self.assertTrue(ok(taken, old_done, now=later + timedelta(minutes=5)))
        # Same agent, two sessions: the newer claimed generation 2; the older one tries to finish.
        mine2 = dict(taken, agent="claude", previous={"agent": "claude", "reason": "timeout",
                                                      "checkpoint": None})
        errs = ok(mine2, lease(status="done", checkpoint=cp()), now=later + timedelta(minutes=5))
        self.assertTrue(any("stale generation" in e for e in errs), errs)

    def test_done_task_cannot_be_reopened(self):
        done = lease(status="done", checkpoint=cp())
        again = lease(agent="chatgpt", generation=2, attempt=2,
                      previous={"agent": "claude", "reason": None, "checkpoint": cp()})
        self.assertTrue(any("is done" in e for e in ok(done, again)))


class FilesAndCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.old = d.TASKS, d.LEASES
        d.TASKS, d.LEASES = base / "tasks", base / "leases"
        d.TASKS.mkdir()
        for tid, files in (("t1", ["trading/a.py"]), ("t2", ["trading/a.py", "trading/b.py"]),
                           ("t3", ["trading/c.py"]), ("t4", ["trading/"])):
            (d.TASKS / f"{tid}.json").write_text(json.dumps(dict(TASK, id=tid, files=files)))

    def tearDown(self):
        d.TASKS, d.LEASES = self.old
        self.tmp.cleanup()

    def test_overlapping_files_cannot_both_be_held(self):
        d.main(["claim", "t1", "--agent", "claude"])
        with self.assertRaises(SystemExit) as e:
            d.main(["claim", "t2", "--agent", "chatgpt"])
        self.assertIn("held by task t1", str(e.exception))
        d.main(["claim", "t3", "--agent", "chatgpt"])
        with self.assertRaises(SystemExit):
            d.main(["claim", "t1", "--agent", "chatgpt"])
        with self.assertRaises(SystemExit) as e:  # a folder holds every file inside it
            d.main(["claim", "t4", "--agent", "codex"])
        self.assertIn("trading/", str(e.exception))
        self.assertTrue(d.overlap("trading/", "trading/a.py"))
        self.assertFalse(d.overlap("trading/a.py", "trading/a.pyc"))

    def test_quota_handoff_cycle(self):
        d.main(["claim", "t1", "--agent", "claude", "--hours", "1", "--model", "Claude Code"])
        d.main(["renew", "t1", "--agent", "claude", "--hours", "1.5"])
        with self.assertRaises(SystemExit):  # a renewal never shortens the lease
            d.main(["renew", "t1", "--agent", "claude", "--hours", "0.5"])
        d.main(["release", "t1", "--agent", "claude", "--reason", "quota", "--sha", SHA,
                "--test", "unit", "--remaining", "write the report"])
        d.main(["claim", "t1", "--agent", "chatgpt"])
        x = json.loads((d.LEASES / "t1.json").read_text())
        self.assertEqual((x["agent"], x["generation"], x["attempt"]), ("chatgpt", 2, 2))
        self.assertEqual(x["previous"]["reason"], "quota")
        self.assertEqual(x["previous"]["checkpoint"]["remaining"], "write the report")
        d.main(["done", "t1", "--agent", "chatgpt", "--sha", SHA, "--test", "unit"])
        self.assertIn("done", "\n".join(d.status()))
        with self.assertRaises(SystemExit):
            d.main(["claim", "t1", "--agent", "claude"])


class ValidateAgainstMain(unittest.TestCase):
    """CI compares a PR's lease with main *now*: a PR that was fine when opened is refused
    once the task moved on main (the git-level fencing check)."""

    def test_pr_from_stale_holder_fails_after_takeover_on_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = lambda *a: subprocess.run(a, cwd=tmp, check=True, capture_output=True)  # noqa: E731
            run("git", "init", "-q", "-b", "main")
            run("git", "config", "user.email", "t@example.com")
            run("git", "config", "user.name", "t")
            hub = Path(tmp, "hub")
            (hub / "tasks").mkdir(parents=True)
            (hub / "leases").mkdir()
            (hub / "tasks/t1.json").write_text(json.dumps(TASK))
            lp = hub / "leases/t1.json"
            lp.write_text(json.dumps(lease()))
            run("git", "add", ".")
            run("git", "commit", "-qm", "claude claims")
            run("git", "checkout", "-qb", "claude-done")
            lp.write_text(json.dumps(lease(status="done", checkpoint=cp())))
            run("git", "commit", "-qam", "claude finishes")
            old = d.TASKS, d.LEASES
            d.TASKS, d.LEASES = hub / "tasks", hub / "leases"
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(d.validate("main", now=T0 + timedelta(minutes=30)), [])
                run("git", "checkout", "-q", "main")
                later = T0 + timedelta(hours=1, minutes=1)
                lp.write_text(json.dumps(lease(
                    agent="chatgpt", generation=2, attempt=2, expires=ts(later + timedelta(hours=1)),
                    previous={"agent": "claude", "reason": "timeout", "checkpoint": None})))
                run("git", "commit", "-qam", "chatgpt takes over")
                run("git", "checkout", "-q", "claude-done")
                errs = d.validate("main", now=later + timedelta(minutes=5))
                self.assertTrue(errs, "stale PR must fail against current main")
            finally:
                os.chdir(cwd)
                d.TASKS, d.LEASES = old


if __name__ == "__main__":
    unittest.main()
