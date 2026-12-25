"""Every seed that ever showed more than five seconds without a stop, again on every push. It takes minutes, so CI runs it
in parts beside the unit tests: ``python -m tests.trading.check_storm_seeds --part 0/4``. (The name keeps it out of
``unittest discover``.)

For each: no flaw at all (nothing twice, nothing reversed, nothing left over, no silent breach). One that is within the
limit today stays within it. One that is over today may stay over only for a reason outside our code, and is
reported as a breach by a red job. In no session may the runner's death or our own waiting be the reason at the entry."""
import argparse
import json
import os
import sys

from tests.trading.storm import flaws

SETTINGS = {"hard": {"mode": "stop", "hard": True}, "near": {"mode": "stop", "near": True}, "stop": {"mode": "stop"}, "cancel": {"mode": "cancel"},
            "live": {"mode": "cancel", "speed": 0.35, "bold": False}}       # the runner as it is, at the speed measured live
OUTSIDE = {("entry", "requests failed")}
OLD_EXIT = {("exit", "slow fill")}      # ``cancel`` takes the stop away: known, counted


ALLOWED = {"hard": OUTSIDE, "near": OUTSIDE, "stop": OUTSIDE, "cancel": OUTSIDE | OLD_EXIT, "live": OLD_EXIT}      # live: no entry may be over, for no reason


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", default="0/1")
    i, n = map(int, ap.parse_args(argv).part.split("/"))
    with open(os.path.join(os.path.dirname(__file__), "storm_seeds.json"), encoding="utf-8") as f:
        seeds = json.load(f)["seeds"]
    todo = [(k, int(s), v) for k in SETTINGS for s, v in sorted(seeds[k].items(), key=lambda x: int(x[0]))]
    bad = 0
    for name, seed, want in todo[i::n]:
        kw = dict(SETTINGS[name])
        out, runs, b, status = flaws(seed, True, kw.pop("mode"), **{"speed": 1, "bold": True, **kw})
        over = b.facts["over"]
        wrong = list(out)
        wrong += [f"{o['part']} {o['s']} s: {o['why']}" for o in over if (o["part"], o["why"]) not in ALLOWED[name]]
        if over and not want["now"]:
            wrong.append(f"was within the limit, now {[(o['part'], o['s']) for o in over]}")
        if over and not (status == "breach" and b.facts["red"]):
            wrong.append(f"over, but {status} and red={b.facts['red']}")
        bad += bool(wrong)
        print(f"{name:6} {seed:4} was {want['was']:14} now {[(o['part'], o['s'], o['why']) for o in over] or 'within'}{'  WRONG: ' + '; '.join(wrong) if wrong else ''}", flush=True)
    print(f"{len(todo[i::n])} sessions, {bad} wrong")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
