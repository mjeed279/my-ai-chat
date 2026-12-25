"""The permanent ledger of the 280 notes: the table of numbers is computed from the rows, never typed.

    python coordination/ledger.py            # check: 280 rows, each once, and the table is theirs
    python coordination/ledger.py --write    # rewrite the table after rows were changed

A row has 11 columns; the tenth says how it stands. "مكررة" and "ليست خطأ" are outside the table: a
duplicate stands with its original.
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

PATH = Path(__file__).with_name("LEDGER-280.md")
KINDS = ("خطأ مؤكد", "خطر محتمل", "نقص اختبار")
STATES = (("عولجت ودُمجت", "🟢"), ("عولجت ولم تُدمج", "🟡"), ("خُففت ولها حد معروف", "🟠"), ("مفتوحة", "🔴"))
BEGIN, END = "<!-- numbers -->", "<!-- /numbers -->"


def rows(text: str) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for line in text.splitlines():
        m = re.match(r"\| (\d+) \|", line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        n = int(m[1])
        if len(cells) != 11 or n in out:
            raise ValueError(f"note {n}: {len(cells)} columns, or listed twice")
        out[n] = cells
    if sorted(out) != list(range(1, 281)):
        raise ValueError(f"missing notes: {sorted(set(range(1, 281)) - set(out))}")
    return out


def state(cells: list[str]) -> str:
    s = cells[9]
    if "مكررة" in s:
        return "dup"
    if s.startswith("🔵"):
        return "wrong"
    for _, mark in STATES:
        if s.startswith(mark):
            return "🟡" if mark == "🟢" and "غير مدموجة" in s else mark
    raise ValueError(f"note {cells[0]}: unknown state {s!r}")


def kind(cells: list[str]) -> str:
    """What was found not to be an error by the first report, and is one after all, counts apart."""
    return next((k for k in KINDS if cells[2].startswith(k)), "other")


def table(text: str) -> str:
    n = Counter((kind(c), state(c)) for c in rows(text).values())
    marks = [m for _, m in STATES]
    out = ["| | " + " | ".join(name for name, _ in STATES) + " | المجموع |", "|---" * (len(STATES) + 2) + "|"]
    for k in KINDS:
        v = [n[k, m] for m in marks]
        out.append(f"| {k} | " + " | ".join(map(str, v)) + f" | {sum(v)} |")
    v = [sum(n[k, m] for k in KINDS) for m in marks]
    out.append("| **المجموع** | " + " | ".join(map(str, v)) + f" | {sum(v)} |")
    dup = sum(c for (_, s), c in n.items() if s == "dup")
    late = sum(c for (k, s), c in n.items() if k == "other" and s not in ("dup", "wrong"))
    out += ["", f"خارج الجدول: {dup} ملاحظة مكررة، و{280 - dup - sum(v)} ليست خطأ في التقرير الأول، ثبت أن {late} منها خطأ وعولج."]
    return "\n".join(out)


def written(text: str) -> str:
    a, b = text.index(BEGIN) + len(BEGIN), text.index(END)
    return text[a:b].strip()


def main(argv: list[str]) -> int:
    text = PATH.read_text(encoding="utf-8")
    if "--write" in argv:
        a, b = text.index(BEGIN) + len(BEGIN), text.index(END)
        PATH.write_text(text[:a] + "\n" + table(text) + "\n" + text[b:], encoding="utf-8")
        return 0
    if written(text) != table(text):
        print("the table does not fit the rows: python coordination/ledger.py --write")
        return 1
    print("ok: 280 notes, the table is theirs")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
