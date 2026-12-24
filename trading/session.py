"""E4: does this paper session count? Asked once, after the close, of the logs of both processes.

A session counts only when all of this is true:
  - the runner's log has no silence over ``GAP`` from the open until it is flat, five minutes
    before the close, hand-overs between two runs included;
  - the independent closer was watching from the open to the close (``closer.coverage``);
  - the session ended in order, every run that touched it was green, from main, on its first
    attempt, and left a whole log, whatever its title; nobody pressed the emergency stop;
  - every trade of the day has its own exposure record, and all are within the limit.
Anything unknown does not count. Nothing here trades, blocks an entry or touches an order.

The verdict is written to the branch ``paper-sessions``, one file a day, with the logs' kinds and times:
GitHub deletes the logs after 90 days. The branch is public, so no amount, price or order id goes there
(``public.py``). An existing day is never replaced.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import os
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

from . import closer, public, run_journal
from .paper import NY, AlpacaPaper

GAP = timedelta(seconds=60)
FLAT = timedelta(minutes=5)
BRANCH = "paper-sessions"
FIRST = "2026-12-23"              # the first kept session
RUNNER, CLOSER = "paper-trading.yml", "paper-closer.yml"


def at(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def silences(logs: list[list[dict]], opened: datetime, until: datetime) -> list[dict]:
    """The stretches over ``GAP`` in which no runner marked its log."""
    seen = sorted({at(e["t"]) for rows in logs for e in rows if e.get("kind") in ("alive", "handoff", "session_end")})
    points = [opened, *(t for t in seen if opened < t < until), until]
    return [{"from": a.isoformat(), "to": b.isoformat(), "seconds": (b - a).total_seconds()} for a, b in zip(points, points[1:]) if b - a > GAP]


def exposure_gaps(day: str, every: list[dict], runner: list[dict]) -> list[str]:
    """What the exposure records leave open. Every run reports all positions since the start, so
    those that ended on an earlier day belong to that day's verdict. The number of trades is the
    broker's own count at the end of the session, or the entries in the logs if they are more."""
    why, proven = [], set()
    for e in (e for e in every if e.get("kind") == "exposure"):
        if e.get("status") in ("ok", "breach") and e.get("start") and e.get("end") and not e.get("still_open"):
            if at(e["end"]).astimezone(NY).date().isoformat() != day:
                continue
            if e["status"] == "ok":
                proven.add(e["start"])
                continue
        why.append(f"exposure breach: {e['no_stop_s']}" if e.get("status") == "breach" and "no_stop_s" in e else "exposure unknown")      # never its error text: it names orders
    ends = [e.get("trades_today") for e in runner if e.get("kind") == "session_end"]
    if not ends or any(type(n) is not int for n in ends):
        why.append("the number of trades is not known")
    logged = {e.get("order") for e in runner if e.get("kind") == "entry" and e.get("filled_qty")}
    trades = max([n for n in ends if type(n) is int] + [len(logged)])
    if len(proven) < trades:
        why.append(f"{trades} trades and {len(proven)} exposure records")
    return why


def judge(day: str, hours: tuple[datetime, datetime] | None, runs: list[dict]) -> dict:
    """``runs``: [{workflow, id, title, conclusion, commit, events or None, problem}] of that day."""
    out = {"day": day, "commits": sorted({r["commit"] for r in runs}), "runs": [{k: r[k] for k in ("workflow", "id", "title", "conclusion")} for r in runs]}
    if hours is None:
        return {**out, "eligible": False, "no_session": True, "reasons": ["the exchange was closed"]}
    opened, close = hours
    why, mine, his = [], [r for r in runs if r["workflow"] == RUNNER], [r for r in runs if r["workflow"] == CLOSER]
    # A run that waited until the session was over changed nothing: only those that marked their log inside it
    # count. ``code``: the bot's own files (``code_of``); a change of the website is not another version.
    active = [r for r in runs if any(e.get("kind") in ("alive", "closer_seen") and opened <= at(e["t"]) < close - FLAT for e in r["events"] or [])]
    out["traded"], versions = sorted({r["commit"] for r in active}), {r.get("code") or r["commit"] for r in active}
    if len(versions) > 1:
        why.append(f"{len(versions)} versions of the code ran in one session")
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
    why += exposure_gaps(day, every, [e for r in mine for e in r["events"] or []])
    why += [f"{e['kind']} at {e['t']}" for e in every if e.get("kind") in ("internal_error", "broker_outage", "leftover_position", "closer_acting", "emergency_stop", "manual_flatten")]
    return {**out, "eligible": not why, "no_session": False, "reasons": why, "open": opened.isoformat(), "close": close.isoformat(),
            "entries_blocked": [[e["t"], e.get("reason")] for e in every if e.get("kind") == "entries_blocked"]}


def collect(repo: str, token: str, day: str, span: tuple[datetime, datetime], get=run_journal._get) -> list[dict]:
    """Every run of both workflows that touched the session, with its log. No title is left out: an
    unknown one is judged like the others. A run started again keeps its first date and number, so
    runs of the last 31 days are looked at, the time GitHub allows for that. Raises while one works."""
    base, out = f"{run_journal.API}/repos/{repo}/actions", []
    opened, close = span
    since = (date.fromisoformat(day) - timedelta(days=31)).isoformat()
    for workflow, prefix in ((RUNNER, "paper-log"), (CLOSER, "closer-log")):
        page, runs, total = 1, {}, None
        while True:
            d = json.loads(get(f"{base}/workflows/{workflow}/runs?created={since}..{day}&per_page=100&page={page}", token))
            runs |= {r["id"]: r for r in d["workflow_runs"]}
            total = d["total_count"]
            if len(d["workflow_runs"]) < 100:
                break
            page += 1
        if len(runs) != total:
            raise RuntimeError(f"{workflow}: {len(runs)} runs of {total}")
        for r in runs.values():
            if at(r["created_at"]) > close + timedelta(hours=1) or (r["status"] == "completed" and at(r["updated_at"]) < opened):
                continue
            if r["status"] != "completed":
                raise RuntimeError(f"run {r['id']} is still {r['status']}")
            x = {"workflow": workflow, "id": r["id"], "title": r["display_title"], "conclusion": r["conclusion"], "commit": r["head_sha"], "events": None, "problem": None}
            out.append(x)
            if r.get("run_attempt") != 1:
                x["problem"] = f"started again (attempt {r.get('run_attempt')}): an earlier log may be hidden"
                continue
            if r.get("head_branch") != "main":
                x["problem"] = f"ran the code of {r.get('head_branch')}"
                continue
            found = [a for a in json.loads(get(f"{base}/runs/{r['id']}/artifacts", token))["artifacts"] if a["name"] == f"{prefix}-{r['id']}" and not a.get("expired")]
            if len(found) == 1:
                try:
                    with zipfile.ZipFile(io.BytesIO(get(f"{base}/artifacts/{found[0]['id']}/zip", token))) as z:
                        x["events"] = run_journal.events("".join(z.read(n).decode() for n in z.namelist() if n.endswith(".jsonl")))
                    x["problem"] = None if x["events"] else "an empty log"
                except (ValueError, zipfile.BadZipFile):
                    x["problem"] = "a damaged log"
                continue
            jobs = json.loads(get(f"{base}/runs/{r['id']}/jobs", token))["jobs"]
            if not found and r["conclusion"] == "cancelled" and not any(j.get("steps") or j.get("runner_id") for j in jobs):
                out.pop()                                       # cancelled while it waited: it never worked
                continue
            x["problem"] = f"worked and left {len(found) or 'no'} log{'s' if found else ''}"
    return out


def bot_files() -> set[str]:
    """What the runner and the closer load, with their configuration and workflows. Research beside them is not the bot."""
    seen, todo = set(), ["paper", "closer"]
    here = os.path.dirname(os.path.abspath(__file__))
    while todo:
        name = todo.pop()
        path = os.path.join(here, *name.split(".")) + ".py"
        if name in seen or not os.path.exists(path):
            continue
        seen.add(name)
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.level:
                base = name.split(".")[:-n.level] if n.level <= name.count(".") + 1 else []
                mod = ".".join([*base, *([n.module] if n.module else [])])
                todo += [mod] if n.module else []
                todo += [".".join(x for x in (mod, a.name) if x) for a in n.names]
    return {f"trading/{n.replace('.', '/')}.py" for n in seen} | {"trading/paper.json", f".github/workflows/{RUNNER}", f".github/workflows/{CLOSER}"}


def code_of(repo: str, token: str, commit: str, get=run_journal._get) -> str:
    """One fingerprint of everything that trades in a commit."""
    bot = bot_files()
    tree = json.loads(get(f"{run_journal.API}/repos/{repo}/git/trees/{commit}?recursive=1", token))
    if tree.get("truncated"):
        raise RuntimeError("the list of files is cut")
    rows = sorted((x["path"], x["sha"]) for x in tree["tree"] if x["type"] == "blob" and x["path"] in bot)
    if not rows:
        raise RuntimeError("no bot in that commit")
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def hours(broker: AlpacaPaper, day: str) -> tuple[datetime, datetime] | None:
    """Open and close of that day from the broker's calendar; None on a day without a session."""
    rows = broker._call("GET", f"/v2/calendar?start={day}&end={day}", shape=(list, ()))
    if not rows:
        return None
    if len(rows) != 1 or rows[0]["date"] != day:
        raise RuntimeError("the calendar answered for another day")
    return tuple(datetime.fromisoformat(f"{day}T{rows[0][k]}").replace(tzinfo=NY).astimezone(timezone.utc) for k in ("open", "close"))


def kept(repo: str, token: str, folder: str, get=run_journal._get) -> dict[str, dict]:
    """{day: file} of one folder of the branch. A folder that does not exist yet is empty."""
    base = f"{run_journal.API}/repos/{repo}/contents"
    root = json.loads(get(f"{base}?ref={BRANCH}", token))
    if folder not in {x["name"] for x in root}:
        return {}
    rows = json.loads(get(f"{base}/{folder}?ref={BRANCH}", token))
    if len(rows) >= 1000:
        raise RuntimeError("the list of kept days may be cut")
    out = {}
    for x in rows:
        blob = json.loads(get(f"{run_journal.API}/repos/{repo}/git/blobs/{x['sha']}", token))
        out[x["name"].removesuffix(".json")] = json.loads(base64.b64decode(blob["content"]))
    return out


def keep(repo: str, token: str, day: str, data: dict, folder: str = "sessions") -> str:
    """Creates the day's file. GitHub refuses to replace one when its hash is not given. Anybody can
    read the branch: anything that is not on the list of ``public.py`` raises before it is sent."""
    public.check(folder, data)
    q = urllib.request.Request(f"{run_journal.API}/repos/{repo}/contents/{folder}/{day}.json", method="PUT", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        data=json.dumps({"message": f"{folder}: {day}", "branch": BRANCH, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}).encode())
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return "kept" if r.status == 201 else f"unexpected answer {r.status}"
    except urllib.error.HTTPError as e:
        return "already kept, not replaced" if e.code == 422 and b"sha" in e.read() else f"refused ({e.code})"


def waiting(broker: AlpacaPaper, now: datetime, done, back: int = 14) -> list[str]:
    """The finished sessions of the last two weeks without a verdict. GitHub starts scheduled jobs
    hours late or not at all: a job that asked only about "today" would lose the day after midnight."""
    last = now.astimezone(NY).date()
    rows = broker._call("GET", f"/v2/calendar?start={last - timedelta(days=back)}&end={last}", shape=(list, ()))
    ends = {c["date"]: datetime.fromisoformat(f"{c['date']}T{c['close']}").replace(tzinfo=NY) for c in rows}
    return sorted(d for d, end in ends.items() if d not in done and FIRST <= d and now >= end + timedelta(minutes=5))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="", help="one session; empty = every finished one without a verdict")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    broker = AlpacaPaper(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""))
    days, code = [date.fromisoformat(a.day).isoformat()] if a.day else waiting(broker, now, kept(repo, token, "sessions")), 0
    if not days:
        print("no finished session waits for a verdict")
    for day in days:
        try:
            h = hours(broker, day)
            if h and now < h[1] + timedelta(minutes=5):
                raise RuntimeError("the session is not over")
            runs = collect(repo, token, day, h) if h else []
            code_at = {c: code_of(repo, token, c) for c in {r["commit"] for r in runs}} if len({r["commit"] for r in runs}) > 1 else {}
            v = public.verdict(judge(day, h, [{**r, "code": code_at.get(r["commit"])} for r in runs]))
            data = public.check("sessions", {"verdict": v, "logs": {f"{r['workflow']}:{r['id']}": public.lines(r["events"] or []) for r in runs},
                                             "logs_hmac": public.seal({"logs": [r["events"] for r in runs]})})
            print(json.dumps(v, indent=1))
            if a.keep and not v["no_session"]:
                said = keep(repo, token, day, data)
                print(said)
                code |= said not in ("kept", "already kept, not replaced")
        except Exception as e:                       # one day that cannot be judged now does not hold up the others
            print(f"{day}: not judged: {type(e).__name__}" + ("" if public.on_github() else f": {e}"))
            code = 1
    return code


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
