"""The complete test run, as CI does it: ``python -m unittest discover``, and nothing is passed over in silence.

    python -m tests.trading.ci                                 # everything, in the environment of requirements-ml.lock.txt
    python -m tests.trading.ci tests.trading.test_forecast     # one module in its own environment: nothing may be skipped

A skipped test looks green. So every skip that CI may show stands in ``SKIPS`` with its reason, and the run
is red when another test is skipped, when a listed one is not skipped any more (then the line goes), when
a test is marked as an expected failure, or when no test was found. It is also red when a test
module cannot be loaded, as with unittest itself.
"""
import sys
import unittest

FORECAST = "needs pandas < 3 (requirements-forecast.lock.txt): the next step of the same job runs the module in that environment, where nothing may be skipped"
SKIPS = {
    "test_forecast.Forecast.*": FORECAST,
    "test_forecast.Clock.*": FORECAST,
    "test_confirm.Confirm.test_registered_files_are_unchanged": "asked before the run only: the result is stored, and its lock names the files of that commit",
    "test_batch1b.Batch1b.test_registered_files_are_unchanged": "asked before the run only: both phases have run",
}


def fits(name: str, pattern: str) -> bool:
    return name == pattern or (pattern.endswith(".*") and name.startswith(pattern[:-1]))


def flaws(result: unittest.TestResult, allowed: dict) -> list[str]:
    out = [] if result.testsRun else ["no test was run"]
    names = [str(getattr(t, "test_case", t).id()).removeprefix("tests.trading.") for t, _ in result.skipped]
    out += [f"skipped without being listed: {n}: {why}" for n, (_, why) in zip(names, result.skipped) if not any(fits(n, p) for p in allowed)]
    out += [f"listed as skipped, but it was not: {p}" for p in allowed if not any(fits(n, p) for n in names)]
    out += [f"marked as an expected failure: {t.id()}" for t, _ in result.expectedFailures]
    out += [f"{p}: a skip without a reason" for p, why in allowed.items() if not why.strip()]
    return out


def main(argv: list[str]) -> int:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(argv) if argv else loader.discover("tests/trading", top_level_dir=".")
    r = unittest.TextTestRunner(verbosity=2).run(suite)
    bad = flaws(r, {} if argv else SKIPS)
    for x in bad:
        print("::error::" + x if len(x) < 500 else x[:500])
    print(f"{r.testsRun} run, {len(r.skipped)} skipped, {len(r.failures)} failures, {len(r.errors)} errors")
    return 0 if r.wasSuccessful() and not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
