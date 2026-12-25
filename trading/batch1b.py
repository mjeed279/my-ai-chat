"""Runner of batch 1-b (``trading/prereg/batch1b.json``), frozen by hash like trading/confirm.py.

Both phases have run and will not run again. The registered files have changed since then, so
``check`` names them. The commit in each result file reproduces it: e85d7a1 for phase 1, 5a8fa9c
for phase 2 (`git checkout <commit>`). No stored result was made by the present code.

    python -m trading.batch1b lock
    python -m trading.batch1b phase1 --csv QQQ.csv --out phase1.json     # tracks A, B, C on 2016-2023
    python -m trading.batch1b phase2 --csv QQQ.csv --out phase2.json     # one confirmation on 2024-2026
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import platform

import numpy as np

from . import confirm as C
from . import opportunity as O
from . import sizing as S
from .data import load_csv, provenance

REG = os.path.join(C.PREREG, "batch1b.json")
LOCK = os.path.join(C.PREREG, "batch1b.lock.json")
RESULT = {p: os.path.join(C.PREREG, f"batch1b.{p}.result.json") for p in ("phase1", "phase2")}
FROZEN = tuple(p for p in C.FROZEN if not p.endswith((".yml", "nyse-2016-2023.json"))) + (
    "trading/prereg/qqq-2016-2023.json", "trading/prereg/batch1b.json", "trading/prereg/nyse-2016-2026.json",
    "trading/opportunity.py", "trading/sizing.py", "trading/batch1b.py", ".github/workflows/batch1b.yml")


def hashes() -> dict:
    return {p: C.sha256(os.path.join(C.ROOT, p)) for p in FROZEN}


def changed() -> list[str]:
    with open(LOCK, encoding="utf-8") as f:
        want = json.load(f)["sha256"]
    now = hashes()
    return sorted(k for k in set(want) | set(now) if want.get(k) != now.get(k))


def config(phase: str) -> tuple[dict, dict, dict]:
    with open(REG, encoding="utf-8") as f:
        reg = json.load(f)
    cfg = copy.deepcopy(C.load_prereg("qqq-2016-2023"))
    cfg["costs"]["taf_max"] = 8.3               # the frozen registration names no cap: only its own code runs without one
    cfg["costs"]["sec_fee_usd_per_million"] += reg["sec_fee_usd_per_million_after_2023"]
    if phase == "phase2":
        cfg["data"].update(start=reg["data"]["confirm_download_from"], end=reg["data"]["confirm"][1])
    with open(os.path.join(C.PREREG, "nyse-2016-2026.json"), encoding="utf-8") as f:
        return reg, cfg, json.load(f)


def report(r: dict) -> str:
    L = []
    if "tests" in r and "passing" in r:
        L += [f"FEATURES passing: {r['passing'] or 'none'}  (trades {r['trades']})",
              f"{'test':<12} {'t':>8} {'null':>8} {'z':>6} {'p adj':>7} {'check t':>9}"]
        L += [f"{k:<12} {v['t']:>8} {v['null_mean']:>8} {v['z']:>6} {v['p_adjusted']:>7} {v['check_t']:>9}" for k, v in r["tests"].items()]
        L.append(f"EXITS on 2016-2023 (described only): {json.dumps(r['exits_described_2016_2023'])}")
    elif "tests" in r:
        L.append(f"CONFIRMATION 2024-2026: {r['trades']} trades, {r['sessions']} sessions")
        L += [f"  {k}: {json.dumps(v)}" for k, v in r["tests"].items()]
    z = r.get("sizing")
    if z:
        L += ["", f"SIZE (net {z['measured_net_bps_per_trade']} bps/trade)",
              f"{'level':>6} {'yr':>7} {'linear':>7} {'Sharpe':>7} {'maxDD':>7} {'limit days':>10} {'liquid.':>7} {'capped':>6} {'x2 cost':>8} {'interest':>8}"]
        for k, v in z["levels"].items():
            L.append(f"{k:>5}% {v['annual_return']:>7.2%} {v['linear_scaling']:>7.2%} {v['sharpe'] or 0:>7} {v['max_drawdown']:>7.2%} {v['daily_limit_days']:>10} "
                     f"{v['liquidations']:>7} {v['margin_capped_entries']:>6} {v['costs_x2']['annual_return']:>8.2%} {v['interest_7pct_full_day']:>8.2%}")
        L.append("five-year paths: level, edge: median yr, p5 yr | P(drawdown > 5/10/15/20%)")
        for k, e in z["paths"].items():
            for f, v in e.items():
                L.append(f"{k:>5}% {f:<20} {v['annual_median']:>7.2%} {v['annual_p05']:>7.2%} | " + " ".join(f"{p:>5.0%}" for p in v["p_drawdown_over"].values()))
        L += [f"methods: {json.dumps(z['methods'])}", f"missed trades: {json.dumps(z['missed'])}", f"one gap: {json.dumps(z['gap'])}"]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["lock", "check", "phase1", "phase2"])
    ap.add_argument("--csv")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "lock":
        if os.path.exists(RESULT["phase1"]):
            raise SystemExit("phase 1 has run: the registration can no longer change")
        with open(LOCK, "w", encoding="utf-8") as f:
            json.dump({"id": "batch1b", "python": "3.12", "sha256": hashes()}, f, indent=1)
            f.write("\n")
        return 0
    diff = changed()
    if diff:
        raise SystemExit(f"not the registered version: {diff}")
    print("lock ok: batch1b")
    if a.cmd == "check":
        return 0
    if os.path.exists(RESULT[a.cmd]):
        raise SystemExit(f"{a.cmd} has already been run")
    reg, cfg, cal = config(a.cmd)
    expected, good, bad = C.sessions(load_csv(a.csv, "QQQ"), cal, cfg["data"])
    if a.cmd == "phase1":
        res, (rows, rets, eq, _) = O.phase1(good, cfg, reg["data"]["explore"][1])
        res["sizing"] = S.study(rows, good, eq, cfg, reg)
    else:
        with open(RESULT["phase1"], encoding="utf-8") as f:
            p1 = json.load(f)
        ex = [r for r in p1["rows"] if r[0][:10] <= reg["data"]["explore"][1]]
        res = O.phase2(good, cfg, reg["data"]["confirm"][0], ex, p1["passing"], cfg["test"])
    res = {"id": "batch1b", "data": provenance(a.csv), "phase": a.cmd, "data_sha256": C.sha256(a.csv), "lock_sha256": C.sha256(LOCK), "python": platform.python_version(),
           "numpy": np.__version__, "commit": os.environ.get("GITHUB_SHA"), "run": os.environ.get("GITHUB_RUN_ID"),
           "missing": C.missing_report(expected, good, bad), **res}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, separators=(",", ":"))
    print(report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
