"""E4: does this paper session count? Asked once, after the close, of the logs of both processes.

A session counts only when all of this is true:
  - the runner's log has no silence over ``GAP`` from the open until it is flat, five minutes
    before the close, hand-overs between two runs included;
  - the independent closer was watching from the open to the close (``closer.coverage``);
  - the session ended in order, every run that worked was green and left a whole log, nobody
    pressed the emergency stop, and no position was without a stop for too long.
Anything unknown does not count. Nothing here trades, blocks an entry or touches an order.

The verdict and the raw logs are written to the branch ``paper-sessions``, one file a day, because
GitHub deletes the logs after 90 days. An existing day is never replaced.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

from . import closer, run_journal
from .paper import NY, AlpacaPaper

GAP = timedelta(seconds=60)
FLAT = timedelta(minutes=5)
BRANCH = "paper-sessions"
RUNNER, CLOSER = "paper-trading.yml", "paper-closer.yml"


def at(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def silences(logs: list[list[dict]], opened: datetime, until: datetime) -> list[dict]:
    """The stretches over ``GAP`` in which no runner marked its log."""
    seen = sorted({at(e["t"]) for rows in logs for e in rows if e.get("kind") in ("alive", "handoff", "session_end")})
    points = [opened, *(t for t in seen if opened < t < until), until]
    return [{"from": a.isoformat(), "to": b.isoformat(), "seconds": (b - a).total_seconds()} for a, b in zip(points, points[1:]) if b - a > GAP]


def judge(day: str, hours: tuple[datetime, datetime] | None, runs: list[dict]) -> dict:
    """``runs``: [{workflow, id, title, conclusion, commit, events or None, problem}] of that day."""
    out = {"day": day, "commits": sorted({r["commit"] for r in runs}), "runs": [{k: r[k] for k in ("workflow", "id", "title", "conclusion")} for r in runs]}
    if hours is None:
        return {**out, "eligible": False, "no_session": True, "reasons": ["the exchange was closed"]}
    opened, close = hours
    why, mine, his = [], [r for r in runs if r["workflow"] == RUNNER], [r for r in runs if r["workflow"] == CLOSER]
    for r in runs:
        name = f"{r['workflow']} {r['id']}"
        if r.get("problem"):
            why.append(f"{name}: {r['problem']}")
        elif r["conclusion"] != "success":
            why.append(f"{name}: {r['conclusion']}")
        if r["title"] == "flatten":
            why.append(f"{name}: emergency stop")
    logs = [r["events"] for r in mine if r["events"]]
    quiet = silences(logs, opened, close - FLAT)
    why += [f"runner silent for {g['seconds']:.0f} s from {g['from']}" for g in quiet]
    if not any(e.get("kind") == "session_end" and at(e["t"]) >= close - FLAT for rows in logs for e in rows):
        why.append("the runner never ended the session")
    watch = closer.coverage([r["events"] for r in his if r["events"]], opened, close, GAP)
    if watch["eligible"] is not True:
        why += [f"closer not watching for {g['seconds']:.0f} s from {g['from']}" for g in watch["gaps"] if g["seconds"] > GAP.total_seconds()]
    every = [e for r in runs for e in r["events"] or []]
    why += [f"exposure {e.get('status')}: {e.get('no_stop_s', e.get('error'))}" for e in every if e.get("kind") == "exposure" and e.get("status") != "ok"]
    why += [f"{e['kind']} at {e['t']}" for e in every if e.get("kind") in ("internal_error", "broker_outage", "leftover_position", "closer_acting", "emergency_stop", "manual_flatten")]
    return {**out, "eligible": not why, "no_session": False, "reasons": why, "open": opened.isoformat(), "close": close.isoformat(),
            "entries_blocked": [[e["t"], e.get("reason")] for e in every if e.get("kind") == "entries_blocked"]}


def collect(repo: str, token: str, day: str, get=run_journal._get) -> list[dict]:
    """Every run created that day in both workflows, with its log. Raises while one still works."""
    base, out = f"{run_journal.API}/repos/{repo}/actions", []
    for workflow, prefix in ((RUNNER, "paper-log"), (CLOSER, "closer-log")):
        page, runs = 1, []
        while True:
            d = json.loads(get(f"{base}/workflows/{workflow}/runs?created={day}&per_page=100&page={page}", token))
            runs += d["workflow_runs"]
            if len(d["workflow_runs"]) < 100:
                break
            page += 1
        if len(runs) != d["total_count"]:
            raise RuntimeError(f"{workflow}: {len(runs)} runs of {d['total_count']}")
        for r in runs:
            if workflow == RUNNER and r["display_title"] not in ("run", "scheduled", "flatten"):
                continue
            if r["status"] != "completed":
                raise RuntimeError(f"run {r['id']} is still {r['status']}")
            x = {"workflow": workflow, "id": r["id"], "title": r["display_title"], "conclusion": r["conclusion"], "commit": r["head_sha"], "events": None, "problem": None}
            found = [a for a in json.loads(get(f"{base}/runs/{r['id']}/artifacts", token))["artifacts"] if a["name"] == f"{prefix}-{r['id']}" and not a.get("expired")]
            if found:
                try:
                    with zipfile.ZipFile(io.BytesIO(get(f"{base}/artifacts/{found[0]['id']}/zip", token))) as z:
                        x["events"] = run_journal.events("".join(z.read(n).decode() for n in z.namelist() if n.endswith(".jsonl")))
                    x["problem"] = None if x["events"] else "an empty log"
                except (ValueError, zipfile.BadZipFile) as e:
                    x["problem"] = f"a damaged log: {e}"[:120]
            else:
                jobs = json.loads(get(f"{base}/runs/{r['id']}/jobs", token))["jobs"]
                if r["conclusion"] == "cancelled" and not any(j.get("steps") or j.get("runner_id") for j in jobs):
                    continue                                    # cancelled while it waited: it never worked
                x["problem"] = "worked and left no log"
            out.append(x)
    return out


def hours(broker: AlpacaPaper, day: str) -> tuple[datetime, datetime] | None:
    """Open and close of that day from the broker's calendar; None on a day without a session."""
    rows = broker._call("GET", f"/v2/calendar?start={day}&end={day}", shape=(list, ()))
    if not rows:
        return None
    if len(rows) != 1 or rows[0]["date"] != day:
        raise RuntimeError("the calendar answered for another day")
    return tuple(datetime.fromisoformat(f"{day}T{rows[0][k]}").replace(tzinfo=NY).astimezone(timezone.utc) for k in ("open", "close"))


def keep(repo: str, token: str, day: str, data: dict) -> str:
    """Creates the day's file. GitHub refuses to replace one when its hash is not given."""
    q = urllib.request.Request(f"{run_journal.API}/repos/{repo}/contents/sessions/{day}.json", method="PUT", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        data=json.dumps({"message": f"Paper session {day}", "branch": BRANCH, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}).encode())
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return "kept" if r.status == 201 else f"unexpected answer {r.status}"
    except urllib.error.HTTPError as e:
        return "already kept, not replaced" if e.code == 422 and b"sha" in e.read() else f"refused ({e.code})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    day = date.fromisoformat(a.day).isoformat() if a.day else now.astimezone(NY).date().isoformat()
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    h = hours(AlpacaPaper(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")), day)
    if h and now < h[1] + timedelta(minutes=5):
        raise SystemExit("the session is not over")
    runs = collect(repo, token, day)
    v = judge(day, h, runs)
    print(json.dumps(v, indent=1))
    if a.keep and not v["no_session"]:
        said = keep(repo, token, day, {"verdict": v, "logs": {f"{r['workflow']}:{r['id']}": r["events"] for r in runs}})
        print(said)
        return 0 if said in ("kept", "already kept, not replaced") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
