"""Mutation check: does a test notice each small change of the code that guards the money?

    python -m tests.trading.mutate                                    # everything (hours for all targets)
    python -m tests.trading.mutate trading/risk.py --budget 120       # at most two minutes of it
    python -m tests.trading.mutate --budget 1500 --seed 7             # another part for every seed

One change at a time (comparison, arithmetic, and/or, not, constant, max/min) is applied to a copy in
memory, and the tests of that file run in a process of their own. What comes of it:
  noticed   an assertion of a test failed. Only this is proof.
  crashed   no assertion failed, but the changed code raised inside a test. Red as well; counted apart.
  hung      the tests did not end in ten times their usual time. Counted apart.
  unloadable  the changed file refuses to be loaded, so it can never run. Counted apart.
  broken    the tests could not be loaded or set up for another reason. That says nothing about them.
  survived  every test passed: a missing test, or a change that cannot matter.
``mutants.json`` is the reviewed list of survivors and broken ones, each with its reason. Anything else
of these two kinds is open and makes the exit code 1. Not collected by unittest; a bounded part runs in
CI in a workflow of its own (mutation.yml), another part every time.
"""
import argparse
import ast
import copy
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import io
import json
import os
import random
import select
import signal
import sys
import time
import unittest
from collections import Counter

BASELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mutants.json")
T = "tests.trading."
# file[:part] -> (functions looked at, or None for all; tests that must notice, the quick ones first)
TARGETS = {
    "trading/risk.py": (None, ["test_risk", "test_risk_edges", "test_mutants.Limits", "test_repairs.Risk", "test_live_guard.Risk", "test_live_guard.Filter"]),
    "trading/live_guard.py": (None, ["test_live_guard.Risk", "test_live_guard.Filter", "test_mutants.Filter", "test_repairs.Risk", "test_risk", "test_risk_edges"]),
    "trading/exposure.py": (None, ["test_repairs.Exposure", "test_repairs.Answers", "test_bracket_exit.Exposure", "test_mutants.Exposure", "test_matching.Edges", "test_matching.Matching", "test_bundle.RealRecords", "test_stop_exit.Records",
                                   "test_matching.Independent"]),
    "trading/matching.py": (["ts", "num", "way", "recount", "match", "counted"], ["test_matching.Matching", "test_matching.Counted", "test_matching.Edges", "test_matching.Independent"]),
    "trading/closer.py": (["runner_at_work", "Closer.reason", "coverage"], ["test_mutants.Closer", "test_closer.Judgement", "test_closer.Coverage", "test_closer.SetUp", "test_session.Verdict", "test_closer.OnlyOurs"]),
    # what decides about protection; the long sessions around it have their own tests (storm.py)
    "trading/paper.py": (["_num", "flag", "way", "AlpacaPaper.slow", "AlpacaPaper.cancel", "Runner._wait", "build_book", "own_fills", "Runner.owns", "Runner.covered", "Runner.cancel_and_settle", "Runner.wrong_price", "Runner.not_ours_to_protect",
                          "Runner.ensure_protection", "Runner.cover_part"],
                         ["test_mutants.PaperHelpers", "test_mutants.Protect", "test_repairs.Answers", "test_repairs.Protection", "test_bundle.Ownership", "test_paper.Races"]),
    # closing, in all three ways: the tests of the two that are not in use take a minute, so this is a part of its own
    "trading/paper.py:exits": (["Runner._flatten"], ["test_repairs.Answers", "test_repairs.Protection", "test_bundle.Ownership", "test_paper.Races", "test_bracket_exit.Normal", "test_bracket_exit.BadAnswers",
                                                     "test_stop_exit.Moving", "test_stop_exit.Compound"]),
}
CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
OPS = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
KINDS = ("same", "text", "gap")         # no test can tell; only a log text or a shown number; a test is missing


def changes(tree):
    """(node index, description, function that edits that node)"""
    out = []
    for i, n in enumerate(ast.walk(tree)):
        if isinstance(n, ast.Compare):
            for j, op in enumerate(n.ops):
                if type(op) in CMP:
                    out.append((i, f"{type(op).__name__}->{CMP[type(op)].__name__}", lambda m, j=j: m.ops.__setitem__(j, CMP[type(m.ops[j])]())))
        elif isinstance(n, ast.BinOp) and type(n.op) in OPS:
            out.append((i, f"{type(n.op).__name__}->{OPS[type(n.op)].__name__}", lambda m: setattr(m, "op", OPS[type(m.op)]())))
        elif isinstance(n, ast.BoolOp):
            out.append((i, "and<->or", lambda m: setattr(m, "op", ast.Or() if isinstance(m.op, ast.And) else ast.And())))
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            out.append((i, "not x->bool(x)", lambda m: (setattr(m, "operand", ast.UnaryOp(ast.Not(), m.operand)))))
        elif isinstance(n, ast.Constant) and type(n.value) in (int, float, bool):
            new = (not n.value) if isinstance(n.value, bool) else n.value + 1 if isinstance(n.value, int) else n.value * 1.5 + 0.5
            out.append((i, f"{n.value!r}->{new!r}", lambda m, new=new: setattr(m, "value", new)))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("max", "min"):
            out.append((i, "max<->min", lambda m: setattr(m.func, "id", "min" if m.func.id == "max" else "max")))
    return out


def owners(tree) -> dict:
    """{id(node): "function" or "Class.method"} for every node inside one; module level is ""."""
    out = {}

    def walk(node, name):
        for c in ast.iter_child_nodes(node):
            inner = f"{name}.{c.name}".strip(".") if isinstance(c, (ast.FunctionDef, ast.ClassDef)) else name
            out[id(c)] = inner
            walk(c, inner)
    walk(tree, "")
    return out


def mutants(path, src, only=None):
    """[(key, line number, changed syntax tree)], the trees made when they are needed."""
    tree, lines = ast.parse(src), src.splitlines()
    nodes, own, seen, out = list(ast.walk(tree)), owners(tree), Counter(), []
    for i, what, edit in changes(tree):
        where = own.get(id(nodes[i]), "")
        if only is not None and not any(where == f or where.startswith(f + ".") for f in only):
            continue
        k = (where, lines[nodes[i].lineno - 1].strip(), what)
        seen[k] += 1

        def make(i=i, edit=edit):
            t = copy.deepcopy(tree)
            edit(list(ast.walk(t))[i])
            return ast.fix_missing_locations(t)
        out.append(((*k, seen[k]), nodes[i].lineno, make))
    return out


class Finder(importlib.abc.MetaPathFinder):
    """Gives the changed code to whoever imports the module first."""

    def __init__(self, module, path, code):
        self.module, self.path, self.code = module, os.path.abspath(path), code

    def find_spec(self, name, path=None, target=None):
        if name != self.module:
            return None
        code = self.code

        class Loader(importlib.machinery.SourceFileLoader):
            def get_code(self, fullname):
                return code
        return importlib.util.spec_from_file_location(name, self.path, loader=Loader(name, self.path))


def through(tb, path) -> bool:
    """Does this traceback pass the changed file?"""
    while tb:
        if os.path.abspath(tb.tb_frame.f_code.co_filename) == os.path.abspath(path):
            return True
        tb = tb.tb_next
    return False


class Result(unittest.TestResult):
    """Stops at the first failed assertion. An error alone is no assertion: go on and look for one."""

    def __init__(self, path):
        super().__init__()
        self.path, self.outcome, self.told, self.bad = os.path.abspath(path), "survived", "", 0

    def say(self, outcome, text):
        order = ("survived", "broken", "crashed", "noticed")
        if order.index(outcome) > order.index(self.outcome):
            self.outcome, self.told = outcome, text

    def judge(self, test, err):
        kind, value, tb = err
        name = f"{test}: {kind.__name__}: {value}"[:200]
        if issubclass(kind, unittest.TestCase.failureException) and isinstance(test, unittest.TestCase) and not isinstance(test, unittest.loader._FailedTest):
            self.say("noticed", name)
            return self.stop()
        inside = through(tb, self.path)
        running = isinstance(test, unittest.TestCase) and not isinstance(test, unittest.loader._FailedTest) and not issubclass(kind, (ImportError, SyntaxError))
        self.say("crashed" if inside and running else "broken", name)
        self.bad += 1
        if self.bad >= 40:
            self.stop()

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.judge(test, err)

    def addError(self, test, err):
        super().addError(test, err)
        self.judge(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.judge(test, err)


def run_tests(names, path) -> dict:
    try:
        importlib.import_module(path[:-3].replace(os.sep, "."))
    except Exception as e:                          # noqa: BLE001
        return {"outcome": "unloadable", "told": f"{type(e).__name__}: {e}"[:200], "tests": 0}
    loader = unittest.TestLoader()
    try:
        suite = loader.loadTestsFromNames(names)
    except BaseException as e:                     # noqa: BLE001 whatever stops the loading is no verdict
        return {"outcome": "unloadable" if through(e.__traceback__, path) else "broken", "told": f"loading: {type(e).__name__}: {e}"[:200], "tests": 0}
    if loader.errors:
        inside = f'File "{os.path.abspath(path)}"' in loader.errors[0]           # raised by the changed file while another module was loaded
        return {"outcome": "unloadable" if inside else "broken", "told": loader.errors[0].strip().splitlines()[-1][:200], "tests": 0}
    r = Result(path)
    suite.run(r)
    return {"outcome": r.outcome if r.testsRun else "broken", "told": r.told, "tests": r.testsRun}


def launch(path, code, names) -> tuple[int, int]:
    """The tests against the changed module in a forked process: nothing that they leave behind, and no
    endless loop, reaches the next one. (process id, where its answer comes from)"""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.setpgid(0, 0)
            os.close(r)
            null = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(null, fd)
            sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
            sys.meta_path.insert(0, Finder(path[:-3].replace(os.sep, "."), path, code))
            os.write(w, json.dumps(run_tests(names, path)).encode())             # less than a pipe holds
        finally:
            os._exit(0)
    os.close(w)
    return pid, r


def every(path, tasks, names, limit, jobs=1):
    """Yields (task, result). ``tasks``: an iterator of (task, code); it may end when it likes."""
    running, tasks = {}, iter(tasks)
    more = True
    while more or running:
        while more and len(running) < jobs:
            try:
                task, code = next(tasks)
            except StopIteration:
                more = False
                break
            pid, fd = launch(path, code, names)
            running[fd] = (task, pid, time.monotonic() + limit)
        if not running:
            break
        ready = select.select(list(running), [], [], max(0, min(e for _, _, e in running.values()) - time.monotonic()))[0]
        late = [fd for fd, (_, _, e) in running.items() if fd not in ready and time.monotonic() >= e]
        for fd in [*ready, *late]:
            task, pid, _ = running.pop(fd)
            data = os.read(fd, 65536) if fd in ready else b""
            os.close(fd)
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            os.waitpid(pid, 0)
            yield task, json.loads(data) if data else {"outcome": "hung" if fd in late else "broken", "told": "no answer in time" if fd in late else "the process died", "tests": 0}


def baseline(path=BASELINE) -> dict:
    """{(file, function, line, change, nth): kind}. Each needs a kind and a reason."""
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)["reviewed"]
    out = {}
    for r in rows:
        k = (r["file"], r["in"], r["line"], r["change"], r.get("nth", 1))
        if r["kind"] not in KINDS or not r["why"].strip() or k in out:
            raise ValueError(f"mutants.json: {k}")
        out[k] = r["kind"]
    return out


def check(path, budget, seed, jobs, known, target=None, out=print) -> dict:
    only, names = target or (TARGETS[path][0], [T + n for n in TARGETS[path][1]])
    path = path.partition(":")[0]
    start = time.monotonic()
    with open(path, encoding="utf-8") as f:
        src = f.read()
    (_, first), = every(path, [(None, compile(src, path, "exec"))], names, 1800)
    if first["outcome"] != "survived":
        raise SystemExit(f"{path}: the tests fail without any change: {first}")
    usual = time.monotonic() - start
    todo = mutants(path, src, only)
    total = len(todo)
    if seed is not None:
        random.Random(seed).shuffle(todo)
    count, new, done = Counter(), [], 0

    def tasks():
        for key, line, make in todo:
            if budget is not None and time.monotonic() - start > budget:
                return
            yield (key, line), compile(make(), path, "exec")
    for (key, line), r in every(path, tasks(), names, max(30, 10 * usual), jobs):
        done += 1
        kind = known.get((path, *key))
        if r["outcome"] in ("survived", "broken") and kind:
            count["reviewed"] += 1
            count["gap"] += kind == "gap"
            continue
        count[r["outcome"]] += 1
        if r["outcome"] in ("survived", "broken"):
            new.append((line, key, r))
    out(f"{path}: {total} changes, {done} tried in {time.monotonic() - start:.0f} s: {count['noticed']} noticed, {count['crashed']} crashed, {count['hung']} hung, {count['unloadable']} unloadable, "
        f"{count['reviewed']} reviewed ({count['gap']} of them a missing test), {len(new)} open")
    for line, (where, text, what, nth), r in sorted(new):
        out(f"   line {line:<5} {r['outcome']:<8} {what:<24} {f'(#{nth}) ' if nth > 1 else ''}{where}: {text}" + (f"   [{r['told']}]" if r["told"] else ""))
    stale = [k for k in known if k[0] == path and total == done and (only is None or any(k[1] == f or k[1].startswith(f + ".") for f in only)) and k[1:] not in {m[0] for m in todo}]
    for k in stale:
        out(f"   not in the code any more: {k[1:]}")
    return {"open": new, "done": done, "total": total, "count": count}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", help="files of TARGETS; none = all")
    ap.add_argument("--budget", type=float, help="seconds for all files together")
    ap.add_argument("--seed", type=int, help="the order; with a budget, which part")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--json", help="the open ones, in the form of mutants.json, to be reviewed")
    a = ap.parse_args(argv)
    paths, known, start, rows = a.paths or list(TARGETS), baseline(), time.monotonic(), []
    for i, p in enumerate(paths):
        left = None if a.budget is None else max(0.0, a.budget - (time.monotonic() - start)) / (len(paths) - i)      # an even share of what is left
        rows += [{"file": p.partition(":")[0], "in": k[0], "line": k[1], "change": k[2], "nth": k[3], "kind": "", "why": r["outcome"]} for _, k, r in check(p, left, a.seed, a.jobs, known)["open"]]
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
