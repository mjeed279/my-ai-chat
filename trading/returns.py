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
from datetime import date

DIR = os.path.join(os.path.dirname(__file__), "returns")


def save(trial: str, source: str, configs: dict[str, dict[str, float | None]], root: str = DIR) -> str:
    for name, days in configs.items():
        check(name, days)
    path = os.path.join(root, f"{trial}.json")
    if os.path.exists(path):
        raise FileExistsError(f"{path}: stored returns are append-only; use a new trial id")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"trial": trial, "source": source, "unit": "daily return",
                   "configs": {k: dict(sorted(v.items())) for k, v in sorted(configs.items())}}, f, separators=(",", ":"))
        f.write("\n")
    return path


def check(name: str, days: dict) -> None:
    if not days:
        raise ValueError(f"{name}: empty")
    for d, v in days.items():
        if date.fromisoformat(d).weekday() > 4:
            raise ValueError(f"{name}: {d} is a weekend")
        if v is not None and not (isinstance(v, (int, float)) and math.isfinite(v) and v > -1):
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
