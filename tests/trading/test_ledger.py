"""The ledger of the 280 notes: on 2026-12-25 its table was overwritten by its first row, and nobody was told."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ledger", ROOT / "coordination" / "ledger.py")
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
TEXT = L.PATH.read_text(encoding="utf-8")


class Ledger(unittest.TestCase):
    def test_every_note_once_and_the_table_is_computed_from_them(self):
        self.assertEqual(len(L.rows(TEXT)), 280)
        self.assertEqual(L.written(TEXT), L.table(TEXT))

    def test_what_happened_on_that_day_is_an_error(self):
        first = next(x for x in TEXT.splitlines() if x.startswith("| 1 |"))
        for bad in (TEXT.replace(first + "\n", ""), TEXT.replace(first, first + "\n" + first), TEXT.replace(first, first + " x |")):
            with self.assertRaises(ValueError):
                L.rows(bad)
        with self.assertRaises(ValueError):
            L.table(TEXT.replace(first, first.replace("🟢", "✅", 1) if "🟢" in first.split("|")[10] else first.replace(first.split("|")[10], " ? ")))

    def test_a_fixed_note_names_its_commit_and_tests_that_exist(self):
        have = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests" / "trading").iterdir() if p.suffix in (".py", ".mjs"))
        for n, c in L.rows(TEXT).items():
            if L.state(c) == "🟢" and c[4] != "لا تعديل جديد":
                self.assertRegex(c[6], r"[0-9a-f]{7}", n)
                for t in re.findall(r"\btest_\w+", c[7]):
                    self.assertTrue(f"def {t}" in have or (ROOT / "tests" / "trading" / f"{t}.py").exists() or t == "test_forecast", f"note {n}: {t}")


if __name__ == "__main__":
    unittest.main()
