"""E4: does this paper session count? Asked once, after the close, of the logs of both processes.

A session counts only when all of this is true:
  - the runner's log has no silence over ``GAP`` from the open until it is flat, five minutes
    before the close, hand-overs between two runs included;
  - it received the market meanwhile: a heartbeat proves a living process, not a working engine, so
    the live bars that its logs count must make up ``BARS`` of those minutes;
  - its decisions are those that its strategy makes again on IEX's history of that day (``decisions.py``), with the
    code of the commit that ran. Those that a later correction of the feed leaves undecided are counted;
  - the independent closer was watching from the open to the close (``closer.coverage``);
  - the session ended in order, every run that touched it was green, from main, on its first
    attempt, and left a whole log, whatever its title; nobody pressed the emergency stop;
  - every trade of the day has its own exposure record, and all are within the limit.
Anything unknown does not count. Nothing here trades, blocks an entry or touches an order.

The verdict is written to the branch ``paper-sessions``, one file a day, with the logs' kinds and times:
GitHub deletes the logs after 90 days. The branch is public, so no amount, price or order id goes there
(``public.py``). An existing day is never replaced. Evidence can still arrive later: a run started
again, a conclusion that changed, a later run that measures a breach in an old position. For a week
every day that counts is asked again, and what contradicts its verdict is kept beside it, in
``late/<day>.json`` (for the matching in ``late-matching``). Such a day does not count any more.
What stands in the branch must do without the logs: the verdict carries the counts it rests on
(``counted``), and whoever reads a kept day judges its published lines again (``contradictions``): one that
counts although its own lines deny it does not count any more.
A changed rule is no evidence: with the same runs and the same logs a day is not judged twice.
"""

from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

from . import closer, public, run_journal, sealed
from .paper import NY, AlpacaPaper

GAP = timedelta(seconds=60)
FLAT = timedelta(minutes=5)
BRANCH = "paper-sessions"
BARS = 0.9
LATE = timedelta(days=7)
SHAPE = {"late": "sessions", "late-matching": "matching"}          # which list of public.py a folder of late evidence follows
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


def engine_gaps(logs: list[list[dict]], opened: datetime, until: datetime) -> list[str]:
    """Did the engine get its bars? Every run counts its live ones when it ends or hands over."""
    counts = [e.get("bars_live") for rows in logs for e in rows if e.get("kind") in ("handoff", "session_end") and opened < at(e["t"])]
    if not counts or any(type(n) is not int or n < 0 for n in counts):
        return [f"live_bars_unknown at {until.isoformat()}"]             # words that public.py knows
    want = (until - opened).total_seconds() / 60
    return [f"too_few_live_bars at {until.isoformat()}"] if sum(counts) < BARS * want else []


def told_later(day: str, runs: list[dict]) -> dict[str, list[str]]:
    """{earlier day: reasons}: breaches that the runs of ``day`` measured in positions that ended before it."""
    out: dict[str, set] = {}
    for e in (e for r in runs for e in r["events"] or []):
        if e.get("kind") == "exposure" and e.get("status") == "breach" and e.get("end") and not e.get("still_open"):
            d = at(e["end"]).astimezone(NY).date().isoformat()
            if d < day:
                out.setdefault(d, set()).add(f"exposure breach: {e.get('no_stop_s')}")
    return {d: sorted(x) for d, x in out.items()}


def changed(old: dict, runs: list[dict]) -> bool:
    """Are these other runs, or other logs, than the kept verdict was made from?"""
    key = lambda rows: sorted(json.dumps([r.get(k) for k in ("workflow", "id", "title", "conclusion")]) for r in rows)  # noqa: E731
    return not public.fits(old.get("logs_hmac"), _logs(runs)) or key((old.get("verdict") or {}).get("runs") or []) != key(runs)


def seal(runs: list[dict]) -> dict:
    return public.seal(_logs(runs))


def _logs(runs: list[dict]) -> dict:
    return {"logs": [r["events"] for r in runs]}


def record(v: dict, runs: list[dict]) -> dict:
    """What is kept of a day, in the form that may be published."""
    return public.check("sessions", {"verdict": public.verdict(v), "logs": {f"{r['workflow']}:{r['id']}": public.lines(r["events"] or []) for r in runs}, "logs_hmac": seal(runs)})


def counts_of(day: str, runs: list[dict]) -> dict:
    """The numbers of a verdict that its published lines cannot show, because orders and entries stay private."""
    mine = [e for r in runs if r["workflow"] == RUNNER for e in r["events"] or []]
    ends = [e.get("trades_today") for e in mine if e.get("kind") == "session_end"]
    ok = {e["start"] for r in runs for e in r["events"] or [] if e.get("kind") == "exposure" and e.get("status") == "ok" and e.get("start") and e.get("end")
          and not e.get("still_open") and at(e["end"]).astimezone(NY).date().isoformat() == day}
    known = [n for n in ends if type(n) is int]
    return {"trades": max([*known, len({e.get("order") for e in mine if e.get("kind") == "entry" and e.get("filled_qty")})]) if known else None, "protected": len(ok)}


def contradictions(data: dict) -> list[str]:
    """What the published lines of a kept day say against its verdict "counts"; [] = they bear it out.
    Needs nothing but the file, so it can still be asked when GitHub has deleted the logs."""
    v, logs = data.get("verdict") or {}, data.get("logs") or {}
    if not isinstance(v, dict) or v.get("eligible") is not True:
        return []
    try:
        opened, close = at(v["open"]), at(v["close"])
        name = {f"{r['workflow']}:{r['id']}": r for r in v["runs"]}
        if set(name) != set(logs):
            return ["runs and logs do not fit"]
        mine, his = ([rows for k, rows in logs.items() if name[k]["workflow"] == w and rows] for w in (RUNNER, CLOSER))
        why = ["a run that did not succeed"] * any(r["conclusion"] != "success" for r in name.values())
        why += ["runner silent"] * bool(silences(mine, opened, close - FLAT)) + engine_gaps(mine, opened, close - FLAT)
        why += ["closer not watching"] * (closer.coverage(his, opened, close, GAP)["eligible"] is not True)
        why += ["the runner never ended the session"] * (not any(e.get("kind") == "session_end" and at(e["t"]) >= close - FLAT for rows in mine for e in rows))
        why += [f"{e['kind']}" for rows in logs.values() for e in rows or [] if e.get("kind") in BAD]
        n = v.get("counted")                         # days kept before 2026-12-26 have none
        if n is not None and not (type(n.get("trades")) is int and n["protected"] >= n["trades"]):
            why.append("trades without their exposure record")
        return why
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        return [f"unreadable: {type(e).__name__}"]


BAD = ("internal_error", "broker_outage", "leftover_position", "closer_acting", "emergency_stop", "manual_flatten")


def judge(day: str, hours: tuple[datetime, datetime] | None, runs: list[dict], decided=(), undecided: int = 0) -> dict:
    """``runs``: [{workflow, id, title, conclusion, commit, events or None, problem}] of that day.
    ``decided``, ``undecided``: what ``decisions.differences`` found."""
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
    why += engine_gaps(logs, opened, close - FLAT)
    watch = closer.coverage([r["events"] for r in his if r["events"]], opened, close, GAP)
    if watch["eligible"] is not True:
        why += [f"closer not watching for {g['seconds']:.0f} s from {g['from']}" for g in watch["gaps"] if g["seconds"] > GAP.total_seconds()]
    every = [e for r in runs for e in r["events"] or []]
    why += exposure_gaps(day, every, [e for r in mine for e in r["events"] or []])
    why += [f"{e['kind']} at {e['t']}" for e in every if e.get("kind") in BAD]
    why += decided
    return {**out, "eligible": not why, "no_session": False, "reasons": why, "open": opened.isoformat(), "close": close.isoformat(), "counted": {**counts_of(day, runs), "undecided": undecided},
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
                        x["events"] = run_journal.events(sealed.read({n: z.read(n) for n in z.namelist()}))
                    for e in x["events"]:
                        run_journal.when(e)                      # here every line needs its time
                    x["problem"] = None if x["events"] else "an empty log"
                except (ValueError, zipfile.BadZipFile):
                    x["events"], x["problem"] = None, "a damaged log"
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


def code_that_ran(repo: str, token: str, commit: str, start: tuple[str, ...], get=run_journal._get) -> dict[str, bytes]:
    """{path: content} of these modules of ``trading`` and of all they import, as they were at ``commit``."""
    out, todo = {}, list(start)
    while todo:
        name = todo.pop()
        path = f"trading/{name.replace('.', '/')}.py"
        if path in out:
            continue
        out[path] = base64.b64decode(json.loads(get(f"{run_journal.API}/repos/{repo}/contents/{path}?ref={commit}", token))["content"])
        for n in ast.walk(ast.parse(out[path])):
            if isinstance(n, ast.ImportFrom) and n.level:
                base = ".".join([*name.split(".")[:-n.level], *([n.module] if n.module else [])])
                todo += [base] if n.module else [".".join(x for x in (base, a.name) if x) for a in n.names]
    return out


@contextlib.contextmanager
def loaded(files: dict[str, bytes]):
    """Those files as a package of their own beside the one of this checkout: gives ``module name -> module``."""
    name = "trading_that_ran_" + hashlib.sha256(json.dumps(sorted((p, hashlib.sha256(x).hexdigest()) for p, x in files.items())).encode()).hexdigest()[:12]
    with tempfile.TemporaryDirectory() as d:
        for p in {os.path.dirname(p) for p in files}:             # their ``__init__`` would load the research
            os.makedirs(os.path.join(d, p), exist_ok=True)
            open(os.path.join(d, p, "__init__.py"), "w").close()
        for p, x in files.items():
            with open(os.path.join(d, p), "wb") as f:
                f.write(x)
        spec = importlib.util.spec_from_file_location(name, os.path.join(d, "trading", "__init__.py"), submodule_search_locations=[os.path.join(d, "trading")])
        sys.modules[name] = importlib.util.module_from_spec(spec)
        try:
            yield lambda module: importlib.import_module(f"{name}.{module}")
        finally:
            for m in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
                del sys.modules[m]


def replayed(repo: str, token: str, day: str, span: tuple[datetime, datetime], runs: list[dict], get=run_journal._get, bars=None) -> tuple[list[str], int]:
    """``decisions.differences`` of the session. Settings, strategy and bar filter are those of the commit that
    ran, never this checkout's: a rule that changed since would judge the bot by what it was not told. Raises when that code
    or the bars cannot be read: then the day waits, it is not judged half."""
    from .paper import STRATEGIES, live_bars
    from . import decisions
    mine = [r for r in runs if r["workflow"] == RUNNER and any(e.get("kind") in ("alive", "session_end") for e in r["events"] or [])]
    if not mine:
        return [], 0                                     # no engine ran: other reasons say so
    commits = sorted({r["commit"] for r in mine})
    cfg = [json.loads(base64.b64decode(json.loads(get(f"{run_journal.API}/repos/{repo}/contents/trading/paper.json?ref={c}", token))["content"])) for c in commits]
    kind = STRATEGIES[cfg[0]["strategy"]]
    module = kind.__module__.split(".", 1)[1]
    code = [code_that_ran(repo, token, c, (module, "live_guard"), get) for c in commits]
    if any({k: c.get(k) for k in ("symbol", "strategy", "allow_short", "warmup_days")} != {k: cfg[0].get(k) for k in ("symbol", "strategy", "allow_short", "warmup_days")} for c in cfg) or any(x != code[0] for x in code):
        return [], 0                                     # two settings or two codes in one day: the versions of the code are a reason already
    c, (opened, close) = cfg[0], span
    read = bars or (lambda a, b: live_bars(c["symbol"], a, b, os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")))
    rows = sorted(read(opened - timedelta(days=int(c.get("warmup_days", 35))), close), key=lambda b: b.ts)
    local = lambda s: at(s).astimezone(NY).replace(tzinfo=None)  # noqa: E731
    with loaded(code[0]) as module_of:
        strategy = getattr(module_of(module), kind.__name__)(allow_short=bool(c.get("allow_short")))
        return decisions.differences(day, strategy, rows, [e for r in mine for e in r["events"]], local, close.astimezone(NY).replace(tzinfo=None), module_of("live_guard").BarFilter())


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
        try:
            d = json.loads(base64.b64decode(blob["content"]))
        except ValueError:
            d = None
        out[x["name"].removesuffix(".json")] = d if isinstance(d, dict) else {}       # a damaged file: the day is there and does not count
    for d in out.values() if folder == "sessions" else ():
        against = contradictions(d)
        if against:
            d["verdict"] = {**d["verdict"], "eligible": False, "reasons": against}
    return out


def keep(repo: str, token: str, day: str, data: dict, folder: str = "sessions") -> str:
    """Creates the day's file. GitHub refuses to replace one when its hash is not given. Anybody can
    read the branch: anything that is not on the list of ``public.py`` raises before it is sent."""
    public.check(SHAPE.get(folder, folder), data)
    q = urllib.request.Request(f"{run_journal.API}/repos/{repo}/contents/{folder}/{day}.json", method="PUT", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        data=json.dumps({"message": f"{folder}: {day}", "branch": BRANCH, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}).encode())
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return "kept" if r.status == 201 else f"unexpected answer {r.status}"
    except urllib.error.HTTPError as e:
        return "already kept, not replaced" if e.code == 422 and b"sha" in e.read() else f"refused ({e.code})"


def waiting(broker: AlpacaPaper, now: datetime, done) -> list[str]:
    """Every finished session since ``FIRST`` without a verdict. GitHub starts scheduled jobs hours late
    or not at all: a job that asked only about "today" would lose the day after midnight, and one that
    asked about two weeks would forget an older day without a word. A day whose logs GitHub has deleted
    gets its verdict too: runs that left no log do not count."""
    last = now.astimezone(NY).date()
    rows = broker._call("GET", f"/v2/calendar?start={FIRST}&end={last}", shape=(list, ()))
    ends = {c["date"]: datetime.fromisoformat(f"{c['date']}T{c['close']}").replace(tzinfo=NY) for c in rows}
    return sorted(d for d, end in ends.items() if d not in done and FIRST <= d and now >= end + timedelta(minutes=5))


def add_late(repo: str, token: str, day: str, v: dict, runs: list[dict], done: dict) -> int:
    """Keeps evidence against a kept day beside it. 0 when that worked."""
    data = record(v, runs)
    print(json.dumps(data["verdict"], indent=1))
    said = keep(repo, token, day, data, "late")
    print(f"{day}: late evidence {said}")
    done[day] = data
    return int(said not in ("kept", "already kept, not replaced"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="", help="one session; empty = every finished one without a verdict")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    broker = AlpacaPaper(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""))
    old = kept(repo, token, "sessions")
    late = kept(repo, token, "late") if a.keep else {}
    counts = lambda d: (old.get(d, {}).get("verdict") or {}).get("eligible") is True and d not in late  # noqa: E731
    days, code = [date.fromisoformat(a.day).isoformat()] if a.day else waiting(broker, now, old), 0
    again = [d for d in sorted(old) if counts(d) and d not in days and d >= (now - LATE).date().isoformat()] if a.keep and not a.day else []
    if not days:
        print("no finished session waits for a verdict")
    for day in [*days, *again]:
        try:
            h = hours(broker, day)
            if h and now < h[1] + timedelta(minutes=5):
                raise RuntimeError("the session is not over")
            runs = collect(repo, token, day, h) if h else []
            code_at = {c: code_of(repo, token, c) for c in {r["commit"] for r in runs}} if len({r["commit"] for r in runs}) > 1 else {}
            if a.keep:
                for d, why in told_later(day, runs).items():
                    if counts(d):
                        code |= add_late(repo, token, d, {"day": d, "eligible": False, "no_session": False, "reasons": why, "commits": [], "runs": []}, [], late)
            if day in again and not (changed(old[day], runs) and counts(day)):
                print(f"{day}: no new evidence")
                continue
            # A rule added later is no evidence against a kept day: only a first verdict asks for the decisions.
            told = replayed(repo, token, day, h, runs) if h and day not in again else ([], 0)
            v = judge(day, h, [{**r, "code": code_at.get(r["commit"])} for r in runs], *told)
            if day in again:
                if v["eligible"]:
                    print(f"{day}: new evidence, and it still counts")
                else:
                    code |= add_late(repo, token, day, v, runs, late)
                continue
            data = record(v, runs)
            print(json.dumps(data["verdict"], indent=1))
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
