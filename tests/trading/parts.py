"""All tests, in parts that CI runs beside each other: ``python -m tests.trading.parts rest|0|..|9``. The slow modules are
named; ``rest`` is everything that discovery finds but them, so a new test can be slow but never forgotten.
No part is green with a skipped test that is not on the list in ci.py."""
import sys
import unittest

from tests.trading.ci import SKIPS, flaws

SLOW = (("test_closer", "test_part_together", "test_e5_rev_05_it_never_enters_never_adds_and_never_sells_what_is_not_ours_long", "test_e5_rev_05_short"), ("test_dead_runner",), ("test_stop_exit",), ("test_storm",),
        *((f"test_e5_rev_05_{side}_beside_somebody_else_{i}",) for side in ("long", "short") for i in (1, 2, 3)))


def cases(suite):
    for x in suite:
        if isinstance(x, unittest.TestSuite):
            yield from cases(x)
        else:
            yield x


def main(which):
    slow = {m for part in SLOW for m in part}
    found = list(cases(unittest.defaultTestLoader.discover("tests/trading", top_level_dir=".")))
    name = lambda t: (t.id() if "_FailedTest" not in t.id() else "failed").split(".")  # noqa: E731 a module that cannot be read belongs to "rest"
    assert slow <= {n for t in found for n in name(t)}, "a slow module is gone"
    want = (lambda t: not slow & set(name(t))) if which == "rest" else (lambda t: bool(set(SLOW[int(which)]) & set(name(t))))
    r = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(t for t in found if want(t)))
    bad = flaws(r, SKIPS if which == "rest" else {})
    for x in bad:
        print("::error::" + x[:480])
    print(f"part {which}: {r.testsRun} run of {len(found)} found, {len(r.skipped)} skipped, {len(r.failures)} failures, {len(r.errors)} errors")
    return not r.wasSuccessful() or bool(bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
