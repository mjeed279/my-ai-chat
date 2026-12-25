"""Entries that an earlier run sent without learning what became of them.

A run writes ``entry_sending`` to its log before each entry and the outcome afterwards. The log is
uploaded whatever happens, so the next run can read it. A run that has read the earlier logs writes
every unknown entry (``order_carried``) and every order of today (``order_confirmed``) it found into
its own and then ``journal_read``: that log
stands for everything before it. So the search goes back to the newest such log, however long the
bot was off. The marker alone is only a word: it ends the search when that log is whole to its last
line, runs forward in time, and says everything it carried before the marker (``accounts``). Of a log
that was cut, the later lines are unknown, so the search goes on behind it. A run that worked and left no log, or a damaged one, is an error: the caller blocks
entries. Only the order itself, or the owner's ``resume`` run after asking the broker, ends an unknown.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta

from . import sealed

API = "https://api.github.com"
WORKFLOW = "paper-trading.yml"
READ = "journal_read"
TITLES = ("run", "scheduled", "resume")
PAGES = 10
NAMED = ("entry_sending", "entry", "entry_error", "order_closed", "order_resolved", "order_carried", "order_confirmed")          # a line of these is about one order
STEP_BACK = timedelta(seconds=5)       # a machine's clock may be corrected by a little


class Broken(RuntimeError):
    """A log is missing or damaged. ``known``: the unknown entries that the readable ones name."""

    def __init__(self, why: str, known: set):
        super().__init__(why)
        self.known = known


def once(pairs: list[tuple]) -> dict:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key twice")
    return dict(pairs)


def when(e: dict) -> datetime:
    t = e.get("t")
    v = datetime.fromisoformat(t.replace("Z", "+00:00")) if isinstance(t, str) else None
    if v is None or v.tzinfo is None:
        raise ValueError("a line without its time")
    return v


def event(line: str) -> dict:
    """One line as the runner writes it: a kind, and the order's id where it is about an order."""
    e = json.loads(line, object_pairs_hook=once)
    if not isinstance(e, dict) or not isinstance(e.get("kind"), str) or not e["kind"]:
        raise ValueError("not an event")
    if (e["kind"] in NAMED or (e["kind"] == "entries_blocked" and e.get("reason") == "order_unknown")) and (not isinstance(e.get("order"), str) or not e["order"]):
        raise ValueError(f"{e['kind']} without its order")
    if e["kind"] == "entry_error" and type(e.get("unknown", True)) is not bool:
        raise ValueError("entry_error: known or unknown?")
    if "t" in e:
        when(e)
    return e


def events(text: str) -> list[dict]:
    """The log's lines. Only the very last one may be cut off: a line is written before the request it
    announces, so a run killed while writing it had not sent anything. Any other damage raises."""
    rows, lines = [], [x for x in text.splitlines() if x.strip()]
    for i, line in enumerate(lines):
        try:
            e = event(line)
        except (ValueError, RecursionError):
            if i == len(lines) - 1 and not text.endswith("\n"):
                break
            raise ValueError(f"line {i + 1} of {len(lines)} is damaged") from None
        rows.append(e)
    return rows


def accounts(text: str, rows: list[dict]) -> bool:
    """Does this log stand for everything before it? ``rows``: its events. The marker must be there, no line
    may be missing at the end, time must not run backwards, and nothing may be carried after the marker."""
    marks = [i for i, e in enumerate(rows) if e["kind"] == READ]
    if len(marks) != 1 or len(rows) != sum(1 for x in text.splitlines() if x.strip()):
        return False
    if any(e["kind"] == "order_carried" for e in rows[marks[0]:]):
        return False
    said = {k: rows[marks[0]][k] for k in ("carried", "confirmed") if k in rows[marks[0]]}       # how many, if the runner says so
    have = {"carried": sum(e["kind"] == "order_carried" for e in rows[:marks[0]]), "confirmed": sum(e["kind"] == "order_confirmed" for e in rows[:marks[0]])}
    if any(type(n) is not int or n > have[k] for k, n in said.items()):
        return False
    if not any("t" in e for e in rows):
        return True
    try:
        times = [when(e) for e in rows]
    except ValueError:
        return False
    return all(b - a >= -STEP_BACK for a, b in zip(times, times[1:]))


def open_ids(rows, sent=()) -> set[str]:
    """Client ids of entries whose fate the events do not tell. ``sent``: open before them."""
    sent = set(sent)
    for e in rows:
        cid = str(e.get("order", ""))
        if "-e-" not in cid:
            continue
        if e.get("kind") == "entry_sending":
            sent.add(cid)
        elif e.get("kind") in ("entry", "order_closed") or (e.get("kind") == "entry_error" and e.get("unknown") is False) \
                or (e.get("kind") == "order_resolved" and e.get("outcome") == "found"):
            sent.discard(cid)
        elif e.get("kind") in ("entry_error", "order_carried") or (e.get("kind") == "entries_blocked" and e.get("reason") == "order_unknown"):
            sent.add(cid)
    return sent


class Unknown(set):
    """The unknown entries. ``confirmed``: the day's orders that the broker acknowledged to earlier runs."""
    confirmed: frozenset = frozenset()


def confirmed_ids(rows, day: date) -> set[str]:
    """Only ``order_confirmed`` says so. Its id carries the day: older ones are the book's business."""
    return {str(e.get("order")) for e in rows if e.get("kind") == "order_confirmed" and f"{day:%Y%m%d}" in str(e.get("order"))}


class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    """The download address is signed: our token must not travel to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "redirect to an unencrypted address", headers, fp)
        return urllib.request.Request(newurl, method="GET")


def _get(url: str, token: str) -> bytes:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.build_opener(_NoAuthRedirect).open(req, timeout=20) as r:
        return r.read()


def listed(answer: bytes, key: str) -> list[dict]:
    """One whole list of GitHub's. A shorter one than it announces could hide a log or a step."""
    d = json.loads(answer)
    rows = d.get(key) if isinstance(d, dict) else None
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise RuntimeError(f"GitHub's list of {key} cannot be read")
    if "total_count" in d and (type(d["total_count"]) is not int or len(rows) < d["total_count"]):
        raise RuntimeError(f"{key}: {len(rows)} of {d['total_count']}")
    return rows


def unresolved(repo: str, token: str, run_id: str, day: date, get=_get, attempt: int = 1) -> Unknown:
    """Walk back to the newest log that accounts for everything before it, then forward again."""
    base = f"{API}/repos/{repo}/actions"
    logs, broken, seen, every, done = [], None, set(), set(), False
    if attempt > 1:                                # GitHub may hide what the attempts before this one sent
        broken = "this run was started again: start a new one"
    for page in range(1, PAGES + 1):
        answer = json.loads(get(f"{base}/workflows/{WORKFLOW}/runs?per_page=100&page={page}", token))
        runs, total = answer["workflow_runs"], answer["total_count"]
        if not isinstance(runs, list) or type(total) is not int:
            raise RuntimeError("GitHub's list of runs cannot be read")
        every |= {r["id"] for r in runs}
        for r in sorted(runs, key=lambda r: r["created_at"], reverse=True):
            if r["id"] in seen or str(r["id"]) == str(run_id) or r.get("display_title") not in TITLES or r["status"] in ("queued", "pending", "waiting", "requested"):
                continue
            seen.add(r["id"])
            if r["status"] != "completed":
                if r["display_title"] == "resume":
                    continue
                raise RuntimeError(f"run {r['id']} is still {r['status']}")
            name = f"paper-log-{r['id']}"
            found = [a for a in listed(get(f"{base}/runs/{r['id']}/artifacts", token), "artifacts") if a["name"] == name and not a.get("expired")]
            again = (r.get("run_attempt") or 1) > 1
            if not found or again:                  # of a run started again every attempt counts, not only the last
                jobs = listed(get(f"{base}/runs/{r['id']}/jobs?filter=all&per_page=100", token), "jobs")
                worked = {j.get("run_attempt") or 1 for j in jobs if (j.get("runner_id") and not j.get("steps")) or any(
                    st.get("name", "").startswith("Run the paper session") and st.get("conclusion") != "skipped" for st in j.get("steps") or [])}
                if len(found) < len(worked) and r["display_title"] != "resume":
                    broken = broken or f"run {r['id']} worked {len(worked)} times and left {len(found)} logs"
                if not found:
                    continue                        # cancelled while it waited: it never sent anything
            whole = len(found) == 1
            for a in sorted(found, key=lambda a: (str(a.get("created_at")), a["id"]), reverse=True):       # newest first, like the runs
                try:
                    with zipfile.ZipFile(io.BytesIO(get(f"{base}/artifacts/{a['id']}/zip", token))) as z:
                        text = sealed.read({n: z.read(n) for n in z.namelist()})
                    rows = events(text)
                    if not rows:
                        raise ValueError("no events in it")
                except (ValueError, zipfile.BadZipFile) as e:
                    broken, whole = broken or f"log of run {r['id']}: {e}", False
                    continue
                logs.append(rows)
                whole = whole and accounts(text, rows)
            if whole:
                done = True
                break
        if done or len(runs) < 100:
            if not done and len(every) < total:            # the walk reached the end of the list, and the list is short
                raise RuntimeError(f"{len(every)} runs of {total}")
            break
    else:
        broken = broken or f"no complete log in the last {PAGES * 100} runs"
    lost, sure = Unknown(), set()
    for rows in reversed(logs):
        lost = Unknown(open_ids(rows, lost))
        sure |= confirmed_ids(rows, day)
    lost.confirmed = frozenset(sure)
    if broken:
        raise Broken(broken, lost)
    return lost
