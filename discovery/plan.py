"""What the judging machine is asked to do, checked by its content and never by its name. Standard library only: it runs before anything is fetched.

    python -m discovery.plan judge-now >> "$GITHUB_ENV"

A rehearsal is only a rehearsal if every one of its commands is of a known form and every date in them is before 2024. A plan to judge is only
the one frozen here, letter by letter, over the four files frozen here."""
import json
import os
import re
import sys

FIRST_KEPT_BACK, WORD = "2024", "opened-once-after-the-review"
MODULES = {"gate": "discovery.gate", "learn": "discovery.learn3", "after": "discovery.honest"}
OPTIONS = {"gate": {"first", "last", "settle", "known"}, "learn": {"pre", "late", "alone", "pit", "refit", "jobs", "last", "silent"}, "after": {"first", "last", "settle", "known"}}
NEEDS = {"gate": {"first", "last", "settle"}, "learn": {"last", "silent"}, "after": {"first", "last", "settle"}}
DATES = {"first", "last", "settle", "known"}
KEYS = {"gate", "learn", "after", "parts", "pre", "late", "data"}
JUDGE = {"gate": f"discovery.gate --first 2024-01-02 --last 2026-12-10 --settle 2026-12-24 --holdout {WORD}",
         "learn": f"discovery.learn3 --pre data/pre.npz --late data/late.npz --alone 1 --pit 2 --refit 6 --jobs day:6:1,day:6:2,day:6:3,day:4:1,day:5:1 --last 2026-12-10 --holdout {WORD}",
         "after": f"discovery.honest --first 2024-01-02 --last 2026-12-10 --settle 2026-12-24 --holdout {WORD}", "parts": 5, "pre": "pre-p3", "late": "late-l3"}

# the four files that were measured, rehearsed and reviewed; other files are another plan, and need another review
DATA = {"auctions": "8f6b5d9ee4dab4d7bffe435b125ef68a210c5ddc4f1faaa6ae693dc2871ae1bf",
        "late": "8b4124913da2d9f189bbad3bd411db826976cc2c6c44d9c49b0ab2a91065668d",
        "panel": "e862e4e5a6b1ff510a3d60c6ec0c1ecb709b31c9e865c53c5a97f54dd863d501",
        "pre": "b111206afd3f58025b2638b43545c551fcff4158d225244d42add7c99f40554a"}


def not_a_rehearsal(plan):
    """Why this content may show the judged years, or None if it is proved that it cannot."""
    if not isinstance(plan, dict) or set(plan) != KEYS:
        return "other keys than a plan has"
    for k, module in MODULES.items():
        words = plan[k].split(" ") if isinstance(plan[k], str) else [""]
        if words[0] != module or len(words) % 2 != 1:
            return f"{k}: not {module} with pairs of option and value"
        pairs = list(zip(words[1::2], words[2::2]))
        names = [o[2:] for o, _ in pairs if o.startswith("--")]
        if len(names) != len(pairs) or len(set(names)) != len(names) or not set(names) <= OPTIONS[k] or not NEEDS[k] <= set(names):
            return f"{k}: options {names}"
        for o, v in pairs:
            if o[2:] in DATES and not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and d < FIRST_KEPT_BACK for d in v.split(",")):
                return f"{k}: {o} {v}"
            if o == "--silent" and v != "1":
                return f"{k}: not silent"
            if not re.fullmatch(r"[A-Za-z0-9:,./-]+", v) or v.startswith("--"):
                return f"{k}: {o} {v}"
    if not (isinstance(plan["parts"], int) and all(re.fullmatch(r"[a-z0-9-]+", str(plan[k])) for k in ("pre", "late"))):
        return "parts, pre or late"
    if not (isinstance(plan["data"], dict) and set(plan["data"]) == {"panel", "auctions", "pre", "late"} and all(re.fullmatch(r"[0-9a-f]{64}", str(h)) for h in plan["data"].values())):
        return "the fingerprints of the data"
    return None


def check(name, plan):
    if name == "rehearse":
        why = not_a_rehearsal(plan)
    elif name == "judge":
        why = None if isinstance(plan, dict) and {k: v for k, v in plan.items() if k != "data"} == JUDGE else "not the frozen plan"
    else:
        why = "neither judge nor rehearse"
    if not why and plan["data"] != DATA:
        why = f"not the files that were reviewed: {sorted(k for k in set(DATA) | set(plan['data']) if plan['data'].get(k) != DATA.get(k))}"
    if why:
        raise SystemExit(f"the plan {name!r} is refused: {why}")
    return plan


def main(folder=os.path.dirname(os.path.abspath(__file__))):
    read = lambda n: json.load(open(os.path.join(folder, n + ".json")))                                    # noqa: E731
    name = read("judge-now")["plan"]
    if name not in ("judge", "rehearse"):
        raise SystemExit(f"the plan {name!r} is refused: neither judge nor rehearse")
    if set(read("judge-now")) != ({"plan", "approved"} if name == "judge" else {"plan", "try"}):
        raise SystemExit("judge-now.json: a judging plan names the commit that was approved, and nothing else")
    j = check(name, read(name))
    with open("data.sha256", "w") as f:
        f.writelines(f"{h}  data/{k}.npz\n" for k, h in j["data"].items())
    return [f"{k}={j[v]}" for k, v in (("GATE", "gate"), ("LEARN", "learn"), ("AFTER", "after"), ("PARTS", "parts"), ("PRE", "pre"), ("LATE", "late"))] + [f"PLAN={name}"]


if __name__ == "__main__":
    print("\n".join(main(*sys.argv[1:])))
