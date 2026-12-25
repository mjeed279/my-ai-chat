"""The checks themselves: the CI run that passes over nothing in silence, the mutation check, the locked
requirements, the workflows, and the list of studies that are older than a repair."""
import ast
import glob
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from tests.trading import ci, mutate

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FROZEN = "batch1b.yml"            # part of a finished registration that cannot run again (batch1b.lock.json): left as it ran


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


class Skips(unittest.TestCase):
    """257: a skipped test looked like a passed one."""

    def run_(self, body, allowed):
        space = {"unittest": unittest}
        exec("class Case(unittest.TestCase):\n" + body, space)  # noqa: S102
        r = unittest.TextTestRunner(stream=io.StringIO()).run(unittest.defaultTestLoader.loadTestsFromTestCase(space["Case"]))
        return ci.flaws(r, allowed)

    def test_only_the_listed_ones(self):
        both = " def test_a(self): self.skipTest('no library')\n def test_b(self): pass\n"
        name = "builtins.Case.test_a"
        self.assertEqual(self.run_(both, {name: "why"}), [])
        self.assertEqual(self.run_(both, {"builtins.Case.*": "why"}), [])
        self.assertEqual(len(self.run_(both, {})), 1)
        self.assertEqual(len(self.run_(both, {name: " "})), 1)
        self.assertEqual(len(self.run_(" def test_b(self): pass\n", {name: "why"})), 1)              # not skipped any more
        self.assertEqual(len(self.run_(" @unittest.expectedFailure\n def test_b(self): self.fail()\n", {})), 1)
        self.assertEqual(len(self.run_(" def test_b(self):\n  with self.subTest(1): self.skipTest('x')\n", {})), 1)
        self.assertEqual(self.run_(" pass\n", {}), ["no test was run"])

    def test_each_listed_one_exists(self):
        for name in ci.SKIPS:
            module, cls, test = name.split(".")
            text = read("tests", "trading", module + ".py")
            self.assertRegex(text, rf"class {cls}\b")
            self.assertTrue(test == "*" or f"def {test}(" in text, name)


class Mutation(unittest.TestCase):
    """256: every exception counted as "the tests noticed"."""

    def check(self, code, test, known=None, budget=None):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("mutated_mod.py", code), ("test_of_it.py", "import unittest\n" + test)):
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
            os.chdir(d)
            try:
                with mock.patch("sys.path", [d, *__import__("sys").path]):
                    return mutate.check("mutated_mod.py", budget, None, 1, known or {}, target=(None, ["test_of_it"]), out=lambda *a: None)
            finally:
                os.chdir(old)

    CASE = "class T(unittest.TestCase):\n def test(self):\n  import mutated_mod as m\n  "

    def test_only_an_assertion_is_proof(self):
        for code, test, want in (
                ("def f(): return 1\n", self.CASE + "self.assertEqual(m.f(), 1)\n", "noticed"),
                ("def f(): return 1\n", self.CASE + "m.f()\n", "survived"),
                ("def f(): return [5, 6][1]\n", self.CASE + "m.f()\n", None),                                              # one change crashes inside, two survive
                ("A = 1\nassert A == 1\n", "import mutated_mod\nclass T(unittest.TestCase):\n def test(self): pass\n", "unloadable"),   # the module cannot be loaded
                ("A = 1\n", "import mutated_mod\nif mutated_mod.A != 1: raise ImportError\nclass T(unittest.TestCase):\n def test(self): pass\n", "broken"),
                ("A = 1\n", "import mutated_mod as m\nclass T(unittest.TestCase):\n @classmethod\n def setUpClass(cls): {1: 1}[m.A]\n def test(self): pass\n", "broken"),
                ("A = 1\n", self.CASE + "{1: 1}[m.A]\n", "broken")):                                                                  # an error of the test, not of the code
            with self.subTest(code=code, test=test):
                r = self.check(code, test)
                if want:
                    self.assertEqual({k for k, n in r["count"].items() if n}, {want})
                    self.assertEqual(bool(r["open"]), want in ("survived", "broken"))
                else:
                    self.assertEqual((r["count"]["crashed"], r["count"]["survived"]), (1, 2))

    def test_an_endless_loop_is_ended(self):
        with mock.patch.object(mutate, "max", lambda *a: 1, create=True):
            r = self.check("def f():\n i = 0\n while i < 3: i = i + 1\n", self.CASE + "m.f()\n")
        self.assertGreater(r["count"]["hung"], 0)

    def test_the_reviewed_list_is_used_and_a_failing_start_is_refused(self):
        code, test = "def f(): return 1\n", self.CASE + "m.f()\n"
        r = self.check(code, test, {("mutated_mod.py", "f", "def f(): return 1", "1->2", 1): "gap"})
        self.assertEqual((r["open"], r["count"]["reviewed"], r["count"]["gap"]), ([], 1, 1))
        with self.assertRaises(SystemExit):
            self.check(code, self.CASE + "self.fail()\n")
        self.assertEqual(self.check(code, test, budget=-1)["done"], 0)

    def test_the_list_names_a_kind_and_a_reason_for_files_that_are_checked(self):
        known = mutate.baseline()
        self.assertTrue(known)
        self.assertLessEqual({k[0] for k in known}, set(mutate.TARGETS))
        with tempfile.TemporaryDirectory() as d:
            path, row = os.path.join(d, "m.json"), {"file": "f", "in": "g", "line": "x", "change": "0->1", "kind": "same", "why": "w"}
            for rows in ([{**row, "kind": ""}], [{**row, "why": " "}], [row, row]):
                with open(path, "w") as f:
                    json.dump({"reviewed": rows}, f)
                with self.assertRaises(ValueError):
                    mutate.baseline(path)

    def test_every_target_exists_with_its_functions_and_tests(self):
        for path, (only, names) in mutate.TARGETS.items():
            path = path.partition(":")[0]
            self.assertTrue(mutate.mutants(path, read(path), only), path)
            self.assertLessEqual(set(only or []), set(mutate.owners(ast.parse(read(path))).values()), path)
            loader = unittest.TestLoader()
            self.assertGreater(loader.loadTestsFromNames([mutate.T + n for n in names]).countTestCases(), 0)
            self.assertEqual(loader.errors, [])


class Queue(unittest.TestCase):
    def test_no_waiting_run_of_the_bot_is_thrown_out(self):
        """60: GitHub kept one waiting run per group and cancelled it for the next. Tried on 2026-12-25: three waited together."""
        for name in ("paper-trading", "paper-closer"):
            block = read(".github", "workflows", name + ".yml").split("\nconcurrency:\n")[1].split("\njobs:")[0]
            self.assertRegex(block, r"(?m)^  queue: max\b")
            self.assertRegex(block, r"(?m)^  cancel-in-progress: false$")


class Locks(unittest.TestCase):
    """279: only the direct packages were pinned, and without hashes."""

    def test_every_package_is_pinned_with_hashes_and_the_direct_ones_are_the_same(self):
        locks = sorted(glob.glob(os.path.join(ROOT, "trading", "requirements-*.lock.txt")))
        self.assertEqual(len(locks), 4)
        for path in locks:
            with open(path, encoding="utf-8") as f:
                lines = [x.rstrip() for x in f if x.strip() and not x.lstrip().startswith("#")]
            have, last = {}, None
            for x in lines:
                m = re.fullmatch(r"([a-z0-9._-]+)(?:\[[a-z,]+\])?==(\S+)(?: ; .*)? \\", x)
                if m:
                    last = m[1]
                    have[last] = [m[2], 0]
                else:
                    self.assertRegex(x, r"^    --hash=sha256:[0-9a-f]{64}( \\)?$")
                    have[last][1] += 1
            self.assertTrue(all(n > 0 for _, n in have.values()))
            for x in read("trading", os.path.basename(path).replace(".lock", "")).splitlines():
                m = re.fullmatch(r"([a-z0-9-]+)==(\S+)", x)
                if m:
                    self.assertEqual(have[m[1]][0], m[2])

    def test_the_workflows_install_nothing_else(self):
        """No workflow but the frozen one may fetch a package that a lock does not name with its hash."""
        for path in glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")):
            name = os.path.basename(path)
            if name == FROZEN:
                continue
            for line in read(path).splitlines():
                code = line.split(" #")[0]
                if re.search(r"\bpip (install|download)\b", code):
                    if name == "lora-cpu.yml" and "torch" in code:       # not on PyPI: one exact build, nothing with it, its hash printed
                        self.assertRegex(code, r"--no-deps .*(torch==2\.8\.0\+cpu$|--no-index wheel/torch-2\.8\.0\+cpu-\*\.whl$)")
                        continue
                    self.assertRegex(code, r"--require-hashes --only-binary :all: .*-r (trading/requirements-[a-z]+\.lock|(\.\./)?\.github/locks/[a-z]+)\.txt", name)
                    self.assertTrue(os.path.exists(os.path.join(ROOT, re.search(r"-r (?:\.\./)?(\S+)", code)[1])), line)
                self.assertNotRegex(code, r"\bnpx\b|\bnpm (install|i|exec)\b", name)
                if "npm ci" in code and "--prefix" in code:
                    where = re.search(r'--prefix "?(?:\$GITHUB_WORKSPACE/)?([\w./-]+)', code)[1]
                    self.assertTrue(os.path.exists(os.path.join(ROOT, where, "package-lock.json")), line)

    def test_the_other_locks_name_every_package_with_its_hash(self):
        folder = os.path.join(ROOT, ".github", "locks")
        for path in (*glob.glob(os.path.join(folder, "*", "package.json")), os.path.join(ROOT, "design", "package.json")):
            want, lock = json.loads(read(path)), json.loads(read(os.path.join(os.path.dirname(path), "package-lock.json")))["packages"]
            for d, v in {**want.get("dependencies", {}), **want.get("devDependencies", {})}.items():
                self.assertEqual(lock["node_modules/" + d]["version"], v)
            for name, p in lock.items():
                self.assertTrue(not name or p.get("inBundle") or (p["integrity"].startswith("sha512-") and p["resolved"].startswith("https://registry.npmjs.org/")), name)
        for path in glob.glob(os.path.join(folder, "*.in")):
            text = read(path[:-3] + ".txt")
            for line in read(path).splitlines():
                if "==" in line:
                    self.assertIn(line + " \\", text)
            self.assertEqual(len(re.findall(r"^\S+==\S+.* \\$", text, re.M)), len(re.findall(r"^[a-z].*==", text, re.M)))


class Workflows(unittest.TestCase):
    """280 and 274: the result of a failed job was lost, and a failed one could look green."""

    def steps(self):
        for path in sorted(glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml"))):
            text, name = read(path), os.path.basename(path)
            if "python -m trading." in text or "python -m tests.trading" in text:
                for step in re.split(r"\n      - ", text)[1:]:
                    yield name, text, step

    def test_what_a_failed_job_found_is_kept(self):
        seen = 0
        for name, _, step in self.steps():
            if "actions/upload-artifact" in step:
                seen += 1
                self.assertRegex(step, r"\n        if: always\(\)", name)
            if "GITHUB_STEP_SUMMARY" in step and name not in (FROZEN, "local-llm.yml"):
                self.assertRegex(step, r"\n        if: always\(\)", name)
        self.assertGreater(seen, 12)

    def test_a_pipe_does_not_hide_a_failure(self):
        for name, text, step in self.steps():
            if re.search(r"\| tee\b", step):
                self.assertTrue("set -o pipefail" in step or re.search(r"\ndefaults:\n  run:\n    shell: bash\b", text), f"{name}: {step[:60]}")

    def test_a_one_line_command_is_one_text_for_yaml(self):
        """``run: pip ... :all: -r x`` is no text but a broken file: the workflow would not start at all."""
        for path in glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")):
            for line in read(path).splitlines():
                m = re.match(r" *(?:- )?(?:run|name|if): ([^|'\"].*)", line)
                self.assertFalse(m and ": " in m[1].split(" #")[0], f"{os.path.basename(path)}: {line}")

    def test_what_reads_the_account_goes_through_the_guard(self):
        """Every tool that gets the paper keys and prints in public ends an error without its text."""
        for tool in ("fills", "session", "matching", "shadow", "sip_delay", "bracket_probe", "race_probe"):
            self.assertIn("public.guard(main)", read("trading", tool + ".py"), tool)


class Studies(unittest.TestCase):
    """171: which stored results are older than which repair."""

    def test_every_stored_study_is_listed_with_repairs_that_came_after_it(self):
        d = json.loads(read("trading", "results_status.json"))
        trials = json.loads(read("trading", "trials.json"))["trials"]
        listed = {s["study"].removeprefix("trials.json: "): s for s in d["studies"]}
        self.assertEqual(len(listed), len(d["studies"]))
        for t in trials:
            s = listed[t["strategy"]]
            self.assertEqual(s["date"], t["date"])
            self.assertTrue(s["run"] is None or t["evidence"].endswith(s["run"]), t["strategy"])
        for s in d["studies"]:
            self.assertTrue(s["effect"].strip())
            self.assertEqual(len(set(s["before"])), len(s["before"]))
            for r in s["before"]:
                self.assertGreaterEqual(d["repairs"][r]["date"], s["date"], s["study"])
        files = {f for s in d["studies"] for f in s.get("files", [])}
        stored = {"trading/returns/" + f for f in os.listdir(os.path.join(ROOT, "trading", "returns")) if f != "index.json"} \
            | {"trading/prereg/" + f for f in os.listdir(os.path.join(ROOT, "trading", "prereg")) if f.endswith(".result.json")}
        self.assertLessEqual(stored, files)
        for f in files:
            self.assertTrue(os.path.exists(os.path.join(ROOT, f)), f)


if __name__ == "__main__":
    unittest.main()
