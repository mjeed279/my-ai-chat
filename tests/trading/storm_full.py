"""All 2020 storm sessions, in parts that CI runs beside each other on the very commit that is judged:
``python -m tests.trading.storm_full --part 0/20 --out DIR``, then ``--sum DIR``. Invented data only.

Three questions, kept apart:
  prevented   no stretch of more than five seconds without a stop;
  detected    where there was one, the session is a breach and a job is red;
  recovered   the stretch ended by itself, how long it took, and nothing was left at the end.
Red: a flaw, a breach that nobody noticed, one that did not end, or one for a reason that is ours."""
import argparse
import glob
import json
import os
import statistics
import sys

from tests.trading.check_storm_seeds import OLD_EXIT, OUTSIDE, SETTINGS
from tests.trading.storm import flaws

RUNS = [(name, name, range(330)) for name in SETTINGS] + [("live, seeds 330-699", "live", range(330, 700))]


def one(setting, seed):
    kw = dict(SETTINGS[setting])
    try:
        out, runs, b, status = flaws(seed, True, kw.pop("mode"), **{"speed": 1, "bold": True, **kw})
    except Exception as e:                                        # the run itself died: the worst flaw
        return {"flaws": [f"died: {type(e).__name__}: {e}"], "over": [], "entries": 0}
    return {"flaws": out, "status": status, "faults": b.faults, **b.facts}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--part")
    ap.add_argument("--out", default=".")
    ap.add_argument("--sum")
    a = ap.parse_args(argv)
    if not a.sum:
        i, n = map(int, a.part.split("/"))
        todo = [(run, setting, seed) for run, setting, seeds in RUNS for seed in seeds][i::n]
        with open(os.path.join(a.out, f"storm-{i}.jsonl"), "w", encoding="utf-8") as f:
            for run, setting, seed in todo:
                f.write(json.dumps({"run": run, "seed": seed, **one(setting, seed)}) + "\n")
        return 0
    rows = [json.loads(x) for p in sorted(glob.glob(os.path.join(a.sum, "**", "storm-*.jsonl"), recursive=True)) for x in open(p, encoding="utf-8")]
    want = {(run, seed) for run, _, seeds in RUNS for seed in seeds}
    bad = [] if {(r["run"], r["seed"]) for r in rows} == want and len(rows) == len(want) else [f"{len(rows)} of {len(want)} sessions"]
    print("| setting | sessions | with entries | prevented | breaches: entry | exit | other | detected | recovered | longest s | median s |\n|" + "---|" * 11)
    for run, setting, _ in RUNS:
        x = [r for r in rows if r["run"] == run]
        over = [r for r in x if r["over"]]
        part = lambda k: sum(any(o["part"] == k for o in r["over"]) for r in over)  # noqa: E731
        seen, ended = [r for r in over if r["status"] == "breach" and r["red"]], [r for r in over if not r["flaws"]]
        long = [max(o["s"] for o in r["over"]) for r in over] or [0]
        print(f"| {run} | {len(x)} | {sum(bool(r['entries']) for r in x)} | {len(x) - len(over)} | {part('entry')} | {part('exit')} | {part('other')} | {len(seen)}/{len(over)} | {len(ended)}/{len(over)} | {max(long)} | {statistics.median(long)} |")
        bad += [f"{run} {r['seed']}: {w}" for r in x for w in r["flaws"]] + [f"{run} {r['seed']}: a breach that nobody noticed" for r in over if r not in seen]
        bad += [f"{run} {r['seed']}: {o}" for r in over for o in r["over"] if (o["part"], o["why"]) not in (OLD_EXIT if setting in ("cancel", "live") else OUTSIDE)]
    print()
    for r in rows:
        for o in r["over"]:
            print(f"{r['run']} {r['seed']}: {o}")
    for x in bad:
        print("::error::" + x[:500])
    print(f"{len(rows)} sessions, {len(bad)} wrong")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
