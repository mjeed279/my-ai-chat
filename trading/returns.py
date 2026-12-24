"""Daily returns of every trial, on one calendar, for joint tests across strategies.

``trading/returns/<trial>.json``: {"trial", "source", "unit", "configs": {name: {date: value}}}.
A value is the day's return; 0.0 is a session without a trade; null is a session with no usable
data. A date absent from a config lies outside its test period. Failed trials are kept too:
a joint bootstrap needs all of them. ``index.json`` lists the trials whose daily returns were
never stored; they count at their raw number until they are regenerated.

    python -m trading.returns            # validate and summarise
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from datetime import date

DIR = os.path.join(os.path.dirname(__file__), "returns")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")          # a trial id becomes a file name: no separator, no leading dot


def save(trial: str, source: str, configs: dict[str, dict[str, float | None]], root: str = DIR) -> str:
    if not isinstance(trial, str) or not NAME.fullmatch(trial) or trial.lower() == "index":
        raise ValueError(f"trial id {trial!r}: letters, digits, '.', '_' and '-' only, and not 'index'")
    if not configs:
        raise ValueError(f"{trial}: no configs")
    for name, days in configs.items():
        check(name, days)
    text = json.dumps({"trial": trial, "source": source, "unit": "daily return",
                       "configs": {k: dict(sorted(v.items())) for k, v in sorted(configs.items())}}, separators=(",", ":"), allow_nan=False) + "\n"
    path = os.path.join(root, f"{trial}.json")
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.link(tmp, path)                             # whole or not at all, and unlike os.replace never over an existing file
    except FileExistsError:
        raise FileExistsError(f"{path}: stored returns are append-only; use a new trial id") from None
    finally:
        os.unlink(tmp)
    return path


def check(name: str, days: dict) -> None:
    if not days:
        raise ValueError(f"{name}: empty")
    for d, v in days.items():
        day = date.fromisoformat(d)
        if day.isoformat() != d:                       # "20260105" is the same day as "2026-01-05" under another key
            raise ValueError(f"{name}: {d!r} is not written YYYY-MM-DD")
        if day.weekday() > 4:
            raise ValueError(f"{name}: {d} is a weekend")
        if v is not None and not (type(v) in (int, float) and math.isfinite(v) and v > -1):
            raise ValueError(f"{name}: bad return on {d}: {v!r}")


def load(root: str = DIR) -> dict[str, dict]:
    """{"trial/config": {date: value}} over every stored trial."""
    out = {}
    for fn in sorted(os.listdir(root)):
        if fn.endswith(".json") and fn != "index.json":
            with open(os.path.join(root, fn), encoding="utf-8") as f:
                t = json.load(f)
            if t["trial"] + ".json" != fn:
                raise ValueError(f"{fn}: trial id {t['trial']!r}")
            for k, v in t["configs"].items():
                check(f"{fn}/{k}", v)
                out[f"{t['trial']}/{k}"] = v
    return out


def aligned(series: dict[str, dict]) -> tuple[list[str], list[str], list[list[float]], list[str]]:
    """(names, dates, rows by date, dropped dates) on the sessions every series covers with
    data. Dates where any series is null are dropped for all, never filled with zero."""
    names = sorted(series)
    common = set.intersection(*(set(series[n]) for n in names)) if names else set()
    bad = sorted(d for d in common if any(series[n][d] is None for n in names))
    dates = sorted(common - set(bad))
    return names, dates, [[series[n][d] for n in names] for d in dates], bad


def main() -> int:
    s = load()
    for k, v in s.items():
        x = [r for r in v.values() if r is not None]
        print(f"{k:<44} {min(v)}..{max(v)}  sessions {len(x):>5}  no data {len(v) - len(x):>3}  mean {sum(x) / len(x) * 1e4:+.3f} bp")
    with open(os.path.join(DIR, "index.json"), encoding="utf-8") as f:
        for m in json.load(f)["not_stored"]:
            print(f"not stored: {m['trial']} ({m['raw_trials']} raw trials): {m['why']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
