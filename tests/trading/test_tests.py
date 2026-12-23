"""The tests themselves: nothing in a TestCase may replace unittest's own methods, and no test may
be hidden by a second one of the same name. (On 2026-12-23 a helper called ``fail`` had silenced
assertions of ``test_network_faults.Unknown``.)"""
import ast
import collections
import glob
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = {n for n in dir(unittest.TestCase) if not n.startswith("__")} - {"setUp", "tearDown", "setUpClass", "tearDownClass", "maxDiff", "longMessage"}


def faults(source: str) -> list[str]:
    tree, out = ast.parse(source), []
    for body, where in [(tree.body, "module")] + [(c.body, c.name) for c in ast.walk(tree) if isinstance(c, ast.ClassDef)]:
        names = [n.name for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        out += [f"{where}.{n} defined twice" for n, k in collections.Counter(names).items() if k > 1]
        if where != "module":
            names += [t.id for n in body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)]
            out += [f"{where}.{n} hides unittest's" for n in names if n in OWN]
    for n in ast.walk(tree):
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self" and t.attr in OWN:
                    out.append(f"line {n.lineno}: self.{t.attr} hides unittest's")
    return out


class Honest(unittest.TestCase):
    def test_every_test_file(self):
        files = glob.glob(os.path.join(HERE, "**", "*.py"), recursive=True)
        self.assertGreater(len(files), 10)
        for p in files:
            with open(p, encoding="utf-8") as f:
                self.assertEqual(faults(f.read()), [], p)

    def test_it_sees_what_it_looks_for(self):
        for bad in ("class A(T):\n def fail(self): pass", "class A(T):\n assertEqual = None", "class A(T):\n def test_a(self): pass\n def test_a(self): pass",
                    "class A(T):\n def setUp(self):\n  self.assertTrue = print", "class A: pass\nclass A: pass"):
            self.assertEqual(len(faults(bad)), 1, bad)


if __name__ == "__main__":
    unittest.main()
