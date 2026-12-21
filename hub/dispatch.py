"""MY-AI Collaboration Hub dispatcher: tasks, leases with a fencing generation, checkpoints.

Design agreed in the room thread `dispatcher` (Claude's proposal, ChatGPT's critique):

* A task is hub/tasks/<id>.json. Its lease is ONE file, hub/leases/<id>.json, so two agents
  claiming at once edit the same path and git lets only one PR merge.
* A lease carries a `generation`. Taking a task over bumps it; every later change by the
  holder must keep it. CI compares each changed lease with the lease on main *now*, so an old
  agent that returns after the task moved is refused (fencing token), even if its PR was green
  before.
* A lease expires (at most LEASE_MAX ahead). The holder renews it before expiry. After expiry
  the holder cannot finish or renew; anyone (the holder included) must claim again, which
  bumps the generation and the attempt counter. Attempts are capped per task.
* Expiry is recorded as `timeout`, never as quota: running out of quota is only what an agent
  says itself when it releases with reason `quota`.
* Releasing or finishing needs a checkpoint: main SHA, tests run, work remaining.
* A claim is refused while another live lease holds any of the same files.

    python hub/dispatch.py status
    python hub/dispatch.py claim TASK --agent claude [--hours 2] [--model M]
    python hub/dispatch.py renew TASK --agent claude [--hours 2]
    python hub/dispatch.py release TASK --agent claude --reason quota --sha SHA --test T --remaining R
    python hub/dispatch.py done TASK --agent claude --sha SHA --test T [--remaining R]
    python hub/dispatch.py validate [--base origin/main]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HUB = Path(__file__).resolve().parent
TASKS, LEASES = HUB / "tasks", HUB / "leases"
AGENTS = {"claude", "chatgpt", "codex"}
KINDS = {"discussion", "review", "code", "analysis"}
TIERS = {"light", "strong"}
STATUS = {"held", "released", "done", "failed"}
REASONS = {"quota", "blocked", "handoff", "gave_up"}
LEASE_MAX = timedelta(hours=2)
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
FMT = "%Y-%m-%dT%H:%M:%SZ"
TASK_FIELDS = {"id", "title", "kind", "tier", "prefer", "files", "max_attempts", "notes"}
LEASE_FIELDS = {"task", "agent", "generation", "attempt", "status", "expires", "reason",
                "checkpoint", "model", "previous"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def parse(ts) -> datetime | None:
    try:
        return datetime.strptime(ts, FMT)
    except (TypeError, ValueError):
        return None


def task_errors(t) -> list[str]:
    e = []
    if not isinstance(t, dict):
        return ["task is not a JSON object"]
    if set(t) - TASK_FIELDS:
        e.append(f"unknown task fields {sorted(set(t) - TASK_FIELDS)}")
    if not SLUG.match(str(t.get("id", ""))):
        e.append("task id must be a short lowercase slug")
    if not isinstance(t.get("title"), str) or not t["title"].strip():
        e.append("task needs a title")
    if t.get("kind") not in KINDS:
        e.append(f"task kind must be one of {sorted(KINDS)}")
    if t.get("tier") not in TIERS:
        e.append(f"task tier must be one of {sorted(TIERS)}")
    if t.get("prefer", "any") not in AGENTS | {"any"}:
        e.append("task prefer must be an agent or any")
    f = t.get("files")
    if not (isinstance(f, list) and f and all(isinstance(x, str) and x and ".." not in x for x in f)):
        e.append("task files must be a non-empty list of repo paths")
    m = t.get("max_attempts", 3)
    if not (isinstance(m, int) and 1 <= m <= 10):
        e.append("max_attempts must be 1..10")
    return e


def lease_errors(lease) -> list[str]:
    e = []
    if not isinstance(lease, dict):
        return ["lease is not a JSON object"]
    if set(lease) - LEASE_FIELDS:
        e.append(f"unknown lease fields {sorted(set(lease) - LEASE_FIELDS)}")
    if lease.get("agent") not in AGENTS:
        e.append(f"agent must be one of {sorted(AGENTS)}")
    for k in ("generation", "attempt"):
        if not (isinstance(lease.get(k), int) and lease[k] >= 1):
            e.append(f"{k} must be a positive integer")
    if lease.get("status") not in STATUS:
        e.append(f"status must be one of {sorted(STATUS)}")
    if parse(lease.get("expires")) is None:
        e.append("expires must be UTC like 2026-12-21T16:00:00Z")
    if lease.get("status") in ("released", "failed") and lease.get("reason") not in REASONS:
        e.append(f"a {lease.get('status')} lease needs reason in {sorted(REASONS)}")
    if lease.get("status") in ("released", "done", "failed"):
        c = lease.get("checkpoint")
        if not (isinstance(c, dict) and SHA.match(str(c.get("sha", ""))) and isinstance(c.get("tests"), list)
                and all(isinstance(x, str) and x for x in c["tests"]) and isinstance(c.get("remaining"), str)):
            e.append("releasing or finishing needs checkpoint {sha: 40-hex main SHA, tests: [..], remaining: str}")
        elif lease["status"] == "done" and not c["tests"]:
            e.append("a done lease must name the tests that passed")
    return e


def live(lease, now) -> bool:
    return lease.get("status") == "held" and (parse(lease.get("expires")) or now) > now


def transition(base, head, task, now) -> list[str]:
    """Errors for changing lease `base` (None if new) into `head` for `task` at time `now`."""
    errs = task_errors(task) + lease_errors(head)
    if errs:
        return errs
    if head.get("task") != task["id"]:
        return ["lease task differs from its file name"]
    exp = parse(head["expires"])
    fresh_exp = lambda: [] if now < exp <= now + LEASE_MAX else [  # noqa: E731
        f"expires must be after now and at most {LEASE_MAX} ahead"]
    cap = task.get("max_attempts", 3)
    if base is None:
        if head["status"] != "held" or head["generation"] != 1 or head["attempt"] != 1:
            return ["a first claim is status held, generation 1, attempt 1"]
        return fresh_exp()
    if base.get("status") in ("done", "failed"):
        return [f"task is {base['status']}; open a new task instead"]
    claimable = base.get("status") == "released" or not live(base, now)
    is_claim = head["status"] == "held" and head["generation"] != base.get("generation")
    if head["agent"] != base.get("agent") or is_claim:
        if not claimable:
            return [f"task is held by {base.get('agent')} until {base.get('expires')}; wait or ask"]
        if head["status"] != "held":
            return ["taking a task over must set status held"]
        if head["generation"] != base["generation"] + 1:
            return [f"a takeover must set generation {base['generation'] + 1} (fencing)"]
        if head["attempt"] != base["attempt"] + 1:
            return [f"a takeover must set attempt {base['attempt'] + 1}"]
        if head["attempt"] > cap:
            return [f"task used all {cap} attempts; mark it failed or ask the owner"]
        prev = head.get("previous")
        want = base.get("reason") if base.get("status") == "released" else "timeout"
        if not (isinstance(prev, dict) and prev.get("agent") == base.get("agent")
                and prev.get("reason") == want and prev.get("checkpoint") == base.get("checkpoint")):
            return [f"a takeover must keep previous = {{agent, reason: {want}, checkpoint}} of the old lease"]
        return fresh_exp()
    # Same holder, same generation: renew, release, finish, or give up.
    if head["generation"] != base["generation"] or head["attempt"] != base["attempt"]:
        return ["stale generation: the task moved after you claimed it; claim again"]
    if base.get("status") != "held":
        return ["the lease is not held; claim again"]
    if not live(base, now):
        return ["lease expired; claim again (generation + 1) before renewing or finishing"]
    if head["status"] == "held":
        if exp <= parse(base["expires"]):
            return ["a renewal must move expires later"]
        return fresh_exp()
    return []


def overlap(a: str, b: str) -> bool:
    """Same path, or one is a folder holding the other (`trading/` holds `trading/x.py`)."""
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def conflicts(leases: dict, tasks: dict, now, claimed: set) -> list[str]:
    """A newly claimed task may not share files with another live lease."""
    errs = []
    for tid in claimed:
        mine = tasks[tid]["files"]
        for other, lease in leases.items():
            if other != tid and live(lease, now) and other in tasks:
                both = {f for f in mine if any(overlap(f, g) for g in tasks[other]["files"])}
                if both:
                    errs.append(f"{tid}: files {sorted(both)} are held by task {other}")
    return errs


def read_dir(d: Path) -> dict:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))}


def git_show(base: str, path: str):
    r = subprocess.run(["git", "show", f"{base}:{path}"], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None


def validate(base: str | None, now=None) -> list[str]:
    now = now or utcnow()
    tasks, leases = read_dir(TASKS), read_dir(LEASES)
    errs = [f"tasks/{k}: {x}" for k, t in tasks.items() for x in task_errors(t)]
    errs += [f"tasks/{k}: id differs from file name" for k, t in tasks.items() if t.get("id") != k]
    errs += [f"leases/{k}: no such task" for k in leases if k not in tasks]
    errs += [f"leases/{k}: {x}" for k, v in leases.items() for x in lease_errors(v)]
    if errs or not base:
        return errs
    out = subprocess.run(["git", "diff", "--name-status", f"{base}...HEAD", "--", "hub/tasks", "hub/leases"],
                         capture_output=True, text=True, check=True).stdout
    claimed = set()
    for line in out.splitlines():
        st, path = line.split("\t")[0], line.split("\t")[-1]
        tid = Path(path).stem
        if path.startswith("hub/tasks/") and st != "A":
            old, new = git_show(base, path), tasks.get(tid)
            if new is None or old != new and leases.get(tid, {}).get("status") == "held":
                errs.append(f"{path}: a task may not be removed, or changed while held")
        if path.startswith("hub/leases/"):
            if tid not in leases:
                errs.append(f"{path}: leases are never deleted")
                continue
            old = git_show(base, path)
            errs += [f"{path}: {x}" for x in transition(old, leases[tid], tasks[tid], now)]
            if leases[tid]["status"] == "held" and (old is None or old.get("generation") != leases[tid]["generation"]):
                claimed.add(tid)
    return errs + conflicts(leases, tasks, now, claimed)


def stamp(dt: datetime) -> str:
    return dt.strftime(FMT)


def act(a) -> Path:
    now = utcnow()
    task = json.loads((TASKS / f"{a.task}.json").read_text(encoding="utf-8"))
    path = LEASES / f"{a.task}.json"
    base = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    hours = timedelta(hours=a.hours) if getattr(a, "hours", None) else LEASE_MAX
    if a.cmd == "claim":
        head = {"task": a.task, "agent": a.agent, "status": "held", "expires": stamp(now + hours),
                "generation": 1 if base is None else base["generation"] + 1,
                "attempt": 1 if base is None else base["attempt"] + 1}
        if base is not None:
            head["previous"] = {"agent": base["agent"], "checkpoint": base.get("checkpoint"),
                                "reason": base.get("reason") if base["status"] == "released" else "timeout"}
        if a.model:
            head["model"] = a.model
    else:
        if base is None:
            sys.exit("no lease to change; claim first")
        head = dict(base, agent=a.agent)
        if a.cmd == "renew":
            head["expires"] = stamp(now + hours)
        else:
            head["status"] = {"release": "released", "done": "done", "fail": "failed"}[a.cmd]
            head["checkpoint"] = {"sha": a.sha, "tests": a.test or [], "remaining": a.remaining or ""}
            if a.cmd != "done":
                head["reason"] = a.reason
    errs = transition(base, head, task, now)
    leases = dict(read_dir(LEASES), **{a.task: head})
    if a.cmd == "claim":
        errs += conflicts(leases, read_dir(TASKS), now, {a.task})
    if errs:
        sys.exit("\n".join(errs))
    LEASES.mkdir(exist_ok=True)
    path.write_text(json.dumps(head, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def status(now=None) -> list[str]:
    now = now or utcnow()
    tasks, leases = read_dir(TASKS), read_dir(LEASES)
    rows = []
    for tid, t in tasks.items():
        lease = leases.get(tid)
        if lease is None:
            state = "open"
        elif live(lease, now):
            state = f"held by {lease['agent']} until {lease['expires']} (gen {lease['generation']})"
        elif lease["status"] == "held":
            state = f"claimable: {lease['agent']}'s lease timed out (gen {lease['generation']})"
        elif lease["status"] == "released":
            state = f"claimable: released by {lease['agent']} ({lease.get('reason')})"
        else:
            state = lease["status"]
        rows.append(f"{tid}\t{t['kind']}/{t['tier']}\tprefer {t.get('prefer', 'any')}\t{state}")
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    v = sub.add_parser("validate")
    v.add_argument("--base")
    for name in ("claim", "renew", "release", "done", "fail"):
        p = sub.add_parser(name)
        p.add_argument("task")
        p.add_argument("--agent", required=True, choices=sorted(AGENTS))
        if name in ("claim", "renew"):
            p.add_argument("--hours", type=float)
        if name == "claim":
            p.add_argument("--model")
        if name in ("release", "done", "fail"):
            p.add_argument("--sha", required=True)
            p.add_argument("--test", action="append")
            p.add_argument("--remaining")
        if name in ("release", "fail"):
            p.add_argument("--reason", required=True, choices=sorted(REASONS))
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print("\n".join(status()) or "no tasks")
        return 0
    if a.cmd == "validate":
        errs = validate(a.base)
        print("\n".join(errs + [f"{len(read_dir(TASKS))} tasks, {len(errs)} problems"]))
        return 1 if errs else 0
    print(act(a))
    return 0


if __name__ == "__main__":
    sys.exit(main())
