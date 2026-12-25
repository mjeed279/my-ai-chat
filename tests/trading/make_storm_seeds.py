"""Rebuilds ``storm_seeds.json``: every seed that ever showed more than five seconds without a stop, with what it shows
now. Not a test. ``python -m tests.trading.make_storm_seeds DIR`` with the ``--out`` files of the five settings."""
import glob
import json
import os
import sys

HERE = os.path.join(os.path.dirname(__file__), "storm_seeds.json")
SETTINGS = {"hard": {"mode": "stop", "hard": True}, "near": {"mode": "stop", "near": True}, "stop": {"mode": "stop"}, "cancel": {"mode": "cancel"}, "live": {"mode": "cancel"}}


def main(folder):
    with open(HERE, encoding="utf-8") as f:
        old = json.load(f)["seeds"]
    now = {}
    for name in SETTINGS:
        for path in glob.glob(os.path.join(folder, f"{name}-*.jsonl")):
            for line in open(path, encoding="utf-8"):
                r = json.loads(line)
                now[name, r["seed"]] = r
        before = os.path.join(folder, f"{name}_before.jsonl")          # the same session with older code: once over is enough
        for line in open(before, encoding="utf-8") if os.path.exists(before) else ():
            r = json.loads(line)
            part = next((k for k in ("entry", "exit", "other") if r.get(k, 0) > 5), None)
            if part:
                old.setdefault(name, {}).setdefault(str(r["seed"]), {"was": f"{part} {r[part]}"})
    out = {}
    for name in SETTINGS:
        rows = {}
        for (n, seed), r in sorted(now.items()):
            if n != name:
                continue
            was = old.get(name, {}).get(str(seed), {}).get("was")
            if was is None and r.get("over"):
                was = f"{r['over'][0]['part']} {r['over'][0]['s']}"
            if was is not None:
                rows[str(seed)] = {"was": was, "now": [[o["part"], o["s"], o["why"]] for o in r.get("over") or []]}
        out[name] = rows
    with open(HERE, "w", encoding="utf-8") as f:
        json.dump({"what": "Seeds of storm.py (--closer --speed 1 --bold) that were once over 5 s without a stop. Kept, not excused: each one still over is a breach.", "seeds": out}, f, indent=0, separators=(",", ":"))
    print({k: (len(v), sum(bool(x["now"]) for x in v.values())) for k, v in out.items()})


if __name__ == "__main__":
    main(sys.argv[1])
