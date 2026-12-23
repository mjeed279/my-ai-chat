"""Mutation check for the risk layer: does a test notice each small change of the code?

    python -m tests.trading.mutate trading/risk.py trading/live_guard.py

One change at a time (comparison, arithmetic, and/or, not, constant, max/min) is applied to a
copy in memory; the unit tests of the risk layer then run. A mutant that passes them all is
printed: either a missing test, or a change that cannot matter, to be explained in REVIEWED.
Not collected by unittest; run by hand and in CI for these two files only.
"""
import ast
import copy
import importlib
import importlib.util
import io
import os
import sys
import unittest

TESTS = ["tests.trading.test_risk", "tests.trading.test_live_guard.Risk", "tests.trading.test_live_guard.Filter",
         "tests.trading.test_risk_edges"]
CMP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq,
       ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is}
OPS = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
SIDE = "side is +1 or -1 here (bad_side is refused above), so the change gives the same result"
REVIEWED = {        # (file, line, change): why no test can tell
    ("trading/risk.py", "dist = (price - signal.stop) * signal.side", "Mult->Div"): SIDE,
    ("trading/risk.py", "if signal.side < 0 and not lim.allow_short:", "Lt->LtE"): SIDE,
    ("trading/risk.py", "if signal.side < 0 and not lim.allow_short:", "0->1"): SIDE,
    ("trading/risk.py", "if signal.target is not None and (signal.target - price) * signal.side <= 0:", "Mult->Div"): SIDE,
}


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
        elif isinstance(n, ast.Constant) and type(n.value) in (int, float, bool):
            new = (not n.value) if isinstance(n.value, bool) else n.value + 1 if isinstance(n.value, int) else n.value * 1.5 + 0.5
            out.append((i, f"{n.value!r}->{new!r}", lambda m, new=new: setattr(m, "value", new)))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("max", "min"):
            out.append((i, "max<->min", lambda m: setattr(m.func, "id", "min" if m.func.id == "max" else "max")))
    return out


def passes(module, tree, path):
    code = compile(ast.fix_missing_locations(tree), path, "exec")
    for name in [m for m in sys.modules if m.startswith(("trading", "tests"))]:
        del sys.modules[name]
    pkg = importlib.import_module("trading.models")  # noqa: F841  (package first)
    for name in [m for m in sys.modules if m.startswith("trading.") and m != "trading.models"]:
        del sys.modules[name]
    spec = importlib.util.find_spec(module)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module] = mod
    try:
        exec(code, mod.__dict__)
        setattr(sys.modules["trading"], module.rsplit(".", 1)[1], mod)
        suite = unittest.defaultTestLoader.loadTestsFromNames(TESTS)
        return unittest.TextTestRunner(stream=io.StringIO(), failfast=True).run(suite).wasSuccessful()
    except Exception:
        return False


def main(paths):
    bad = 0
    for path in paths:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        tree, module, lines = ast.parse(src), path[:-3].replace(os.sep, "."), src.splitlines()
        assert passes(module, copy.deepcopy(tree), path), "the tests fail without any change"
        todo, survived = changes(tree), []
        for i, what, edit in todo:
            t = copy.deepcopy(tree)
            node = list(ast.walk(t))[i]
            edit(node)
            if passes(module, t, path):
                survived.append((node.lineno, lines[node.lineno - 1].strip(), what))
        new = [s for s in survived if (path, s[1], s[2]) not in REVIEWED]
        print(f"{path}: {len(todo)} changes, {len(todo) - len(survived)} noticed, {len(survived) - len(new)} reviewed, {len(new)} open")
        for s in new:
            print("   line %d  %-34s %s" % (s[0], s[2], s[1]))
        bad += len(new)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
