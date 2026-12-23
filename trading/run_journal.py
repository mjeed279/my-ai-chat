"""Entries that an earlier run sent without learning what became of them.

A run writes ``entry_sending`` to its log before each entry and the outcome afterwards. The log is
uploaded whatever happens, so the next run can read it. A run that has read the earlier logs writes
every unknown entry (``order_carried``) and every order of today (``order_confirmed``) it found into
its own and then ``journal_read``: that log
stands for everything before it. So the search goes back to the newest such log, however long the
bot was off. A run that worked and left no log, or a damaged one, is an error: the caller blocks
entries. Only the order itself, or the owner's ``resume`` run after asking the broker, ends an unknown.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date

API = "https://api.github.com"
WORKFLOW = "paper-trading.yml"
READ = "journal_read"
TITLES = ("run", "scheduled", "resume")
PAGES = 10


class Broken(RuntimeError):
    """A log is missing or damaged. ``known``: the unknown entries that the readable ones name."""

    def __init__(self, why: str, known: set):
        super().__init__(why)
        self.known = known


def events(text: str) -> list[dict]:
    """The log's lines. Only the very last one may be cut off: a line is written before the request it
    announces, so a run killed while writing it had not sent anything. Any other damage raises."""
    rows, lines = [], [x for x in text.splitlines() if x.strip()]
    for i, line in enumerate(lines):
        try:
            e = json.loads(line)
            if not isinstance(e, dict):
                raise ValueError("not an event")
        except ValueError:
            if i == len(lines) - 1 and not text.endswith("\n"):
                break
            raise ValueError(f"line {i + 1} of {len(lines)} is damaged") from None
        rows.append(e)
    return rows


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


def unresolved(repo: str, token: str, run_id: str, day: date, get=_get) -> Unknown:
    """Walk back to the newest log that accounts for everything before it, then forward again."""
    base = f"{API}/repos/{repo}/actions"
    logs, broken, seen, done = [], None, set(), False
    for page in range(1, PAGES + 1):
        runs = json.loads(get(f"{base}/workflows/{WORKFLOW}/runs?per_page=100&page={page}", token))["workflow_runs"]
        for r in sorted(runs, key=lambda r: r["created_at"], reverse=True):
            if r["id"] in seen or str(r["id"]) == str(run_id) or r.get("display_title") not in TITLES or r["status"] in ("queued", "pending", "waiting", "requested"):
                continue
            seen.add(r["id"])
            if r["status"] != "completed":
                if r["display_title"] == "resume":
                    continue
                raise RuntimeError(f"run {r['id']} is still {r['status']}")
            name = f"paper-log-{r['id']}"
            found = [a for a in json.loads(get(f"{base}/runs/{r['id']}/artifacts", token))["artifacts"] if a["name"] == name and not a.get("expired")]
            if not found:
                jobs = json.loads(get(f"{base}/runs/{r['id']}/jobs", token))["jobs"]
                if r["display_title"] != "resume" and (
                        any(st.get("name", "").startswith("Run the paper session") and st.get("conclusion") != "skipped" for j in jobs for st in j.get("steps") or [])
                        or any(j.get("runner_id") and not j.get("steps") for j in jobs)):
                    broken = broken or f"run {r['id']} worked and left no log"
                continue                            # cancelled while it waited: it never sent anything
            with zipfile.ZipFile(io.BytesIO(get(f"{base}/artifacts/{found[0]['id']}/zip", token))) as z:
                text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".jsonl"))
            try:
                rows = events(text)
                if not rows:
                    raise ValueError("no events in it")
            except ValueError as e:
                broken = broken or f"log of run {r['id']}: {e}"
                continue
            logs.append(rows)
            if any(e.get("kind") == READ for e in rows):
                done = True
                break
        if done or len(runs) < 100:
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
