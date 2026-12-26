"""The name of a plan proves nothing. Standard library only: run by the judging machine itself before it fetches anything."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error

from discovery import once, plan

HERE = os.path.dirname(os.path.abspath(__file__))
JUDGE, REHEARSE = (json.load(open(os.path.join(HERE, n + ".json"))) for n in ("judge", "rehearse"))
MIXED = [JUDGE, REHEARSE | {"after": JUDGE["after"]}, REHEARSE | {"gate": JUDGE["gate"]}, REHEARSE | {"learn": JUDGE["learn"]},
         REHEARSE | {"after": REHEARSE["after"].replace("2023-12-14", "2024-01-05")}, REHEARSE | {"after": REHEARSE["after"].replace("2023-12-29", "2024-01-05")},
         REHEARSE | {"after": REHEARSE["after"] + " --hold " + plan.WORD}, REHEARSE | {"after": REHEARSE["after"] + " --last 2026-12-10"}, REHEARSE | {"after": REHEARSE["after"] + " --last=2026-12-10"},
         REHEARSE | {"after": REHEARSE["after"].replace("discovery.honest", "discovery.stress")}, REHEARSE | {"learn": REHEARSE["learn"].replace(" --silent 1", "")}, REHEARSE | {"learn": REHEARSE["learn"].replace("--silent 1", "--silent 0")},
         REHEARSE | {"after": REHEARSE["after"].split(" --last")[0]}, REHEARSE | {"after": REHEARSE["after"] + "\nPLAN=judge"}, REHEARSE | {"pre": "x\nAFTER=y"}, REHEARSE | {"also": 1}, {}, None, []]
OTHER = [x | {"data": x["data"] | {k: "0" * 64}} for x in (JUDGE, REHEARSE) for k in sorted(plan.DATA)]                  # one file changed, alone


def step(c, s="completed", name="Verdict"):
    return {"jobs": [{"steps": [{"name": "Gate", "conclusion": "success", "status": "completed"}, {"name": name, "conclusion": c, "status": s}]}]}


def hub(*runs):
    """Runs as (name of the plan, its content, attempts); a name or content of None: the file is not there."""
    def ask(path, raw=False):
        if path.startswith("actions/workflows/"):
            return {"total_count": len(runs) + 1, "workflow_runs": [{"id": 99, "head_sha": "now", "run_attempt": 1}] + [{"id": i, "head_sha": str(i), "run_attempt": len(r[2])} for i, r in enumerate(runs)]}
        if path.startswith("contents/"):
            name, content, _ = runs[int(path.split("=")[1])]
            x = {"plan": name} if "judge-now" in path else content
            if name is None or x is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
            return x
        i, k = int(path.split("/")[2]), int(path.split("/")[4])
        return runs[i][2][k - 1]
    return ask


class Plan(unittest.TestCase):
    def test_the_two_plans_as_they_are(self):
        self.assertIs(plan.check("judge", JUDGE), JUDGE)
        self.assertIs(plan.check("rehearse", REHEARSE), REHEARSE)

    def test_a_judging_plan_under_the_name_of_a_rehearsal(self):
        for x in MIXED:
            with self.assertRaises(SystemExit, msg=str(x)):
                plan.check("rehearse", x)
        for x in (REHEARSE, JUDGE | {"after": JUDGE["after"].replace("2024-01-02", "2025-01-02")}, JUDGE | {"parts": 4}):
            with self.assertRaises(SystemExit):
                plan.check("judge", x)

    def test_other_files_than_those_reviewed(self):
        self.assertEqual(len(OTHER), 8)
        for x in OTHER + [JUDGE | {"data": {}}, JUDGE | {"data": plan.DATA | {"more": "0" * 64}}, JUDGE | {"data": {k: v for k, v in plan.DATA.items() if k != "late"}}]:
            for name in ("judge", "rehearse"):
                with self.assertRaises(SystemExit):
                    plan.check(name, x)

    def test_only_the_commit_that_was_approved(self):
        sha, head = "a" * 40, "b" * 40
        good = {"status": "ahead", "merge_base_commit": {"sha": sha}, "files": [{"filename": "discovery/judge-now.json"}]}
        run = {"head_sha": sha, "status": "completed", "conclusion": "success"}

        def said(diff=good, run=run, name="rehearse", content=REHEARSE, sha=sha):
            return once.approved(sha, head, lambda path, raw=False: diff if path == f"compare/{sha}...{head}" else {"workflow_runs": [run] if run else []} if path.startswith("actions/") else {"plan": name} if "judge-now" in path else content)
        self.assertIsNone(said())
        for f in ("discovery/honest.py", "discovery/judge.json", ".github/workflows/discovery-judge.yml", "trading/requirements-ml.lock.txt"):
            self.assertIn(f, said(good | {"files": good["files"] + [{"filename": f}]}))
        for diff in (good | {"files": []}, good | {"status": "diverged"}, good | {"status": "identical", "files": []}, good | {"merge_base_commit": {"sha": head}}):
            self.assertIsNotNone(said(diff))
        self.assertIsNotNone(said(run=None))
        self.assertIsNotNone(said(run=run | {"conclusion": "failure"}))
        self.assertIsNotNone(said(run=run | {"status": "in_progress", "conclusion": None}))
        self.assertIsNotNone(said(run=run | {"head_sha": head}))
        self.assertIsNotNone(said(name="judge", content=JUDGE))
        self.assertIsNotNone(said(content=JUDGE))
        for x in (None, "", "main", 5):
            self.assertIsNotNone(said(sha=x))

    def test_refused_before_a_line_is_written(self):
        """As the workflow calls it: names and contents changed on the disk."""
        with tempfile.TemporaryDirectory() as d:
            here = os.getcwd()
            os.chdir(d)
            try:
                for name, content, good in (("rehearse", REHEARSE, True), ("judge", JUDGE, True), ("rehearse", JUDGE, False), ("judge", REHEARSE, False), ("other", REHEARSE, False), ("../rehearse", REHEARSE, False), *((n, x, False) for x in OTHER for n in ("judge", "rehearse"))):
                    shutil.rmtree("x", ignore_errors=True)
                    os.makedirs("x")
                    json.dump({"plan": name} | ({"approved": "a" * 40} if name == "judge" else {"try": 1}), open("x/judge-now.json", "w"))
                    json.dump(content, open(f"x/{os.path.basename(name)}.json", "w"))
                    if good:
                        self.assertIn(f"PLAN={name}", plan.main("x"))
                        os.remove("data.sha256")
                    else:
                        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()) as out:
                            plan.main("x")
                        self.assertEqual(out.getvalue(), "")
                        self.assertFalse(os.path.exists("data.sha256"))
            finally:
                os.chdir(here)

    def test_only_one_look(self):
        used = lambda *runs: once.used("99", "1", hub(*runs))                                       # noqa: E731
        self.assertIsNone(used())
        self.assertIsNone(used(("rehearse", REHEARSE, [step("success")]), ("judge", JUDGE, [step("skipped")])))                  # the second stopped at the gate
        for c, s in (("success", "completed"), ("failure", "completed"), (None, "in_progress"), ("cancelled", "completed")):
            self.assertIn("run 1,", used(("rehearse", REHEARSE, [step("success")]), ("judge", JUDGE, [step(c, s)])))
        for x in MIXED:                                                                              # whatever it was called, it was a look
            self.assertIn("run 0,", used(("rehearse", x, [step("failure")])))
            self.assertIsNone(used(("rehearse", x, [step("skipped")])))
        self.assertIsNone(used((None, None, [step("skipped")])))                                       # the run of a push that took the plan away
        self.assertIn("run 0", used((None, None, [step("success")])))
        self.assertIn("run 0", used(("rehearse", None, [step("success")])))
        self.assertIn("run 0", used(("judge", JUDGE, [{"jobs": [{"steps": []}]}])))                      # nothing told about its steps
        self.assertIn("attempt 1", used(("judge", JUDGE, [step("success"), step("skipped")])))
        self.assertIn("attempt 2", once.used("99", "2", hub()))
        with self.assertRaises(RuntimeError):
            once.used("99", "1", lambda path, raw=False: {"total_count": 5, "workflow_runs": []})


if __name__ == "__main__":
    unittest.main()
