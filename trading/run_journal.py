"""Entries that an earlier run of today sent without learning what became of them.

A run writes ``entry_sending`` to its log before each entry and the outcome afterwards. The log is
uploaded whatever happens, so the next run can read it. A run that worked today and left no readable
log raises: the caller blocks entries, because nobody knows what it sent.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, timedelta

API = "https://api.github.com"
WORKFLOW = "paper-trading.yml"


def open_ids(lines, day: date) -> set[str]:
    """Client ids of the day's entries whose fate the log does not tell."""
    sent: set[str] = set()
    for line in lines:
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except ValueError:                          # the last line of a run that was killed while writing
            continue
        cid = str(e.get("order", ""))
        if f"-e-{day:%Y%m%d}" not in cid:
            continue
        if e.get("kind") == "entry_sending":
            sent.add(cid)
        elif e.get("kind") == "entry" or (e.get("kind") == "entry_error" and e.get("unknown") is False) \
                or (e.get("kind") == "order_resolved" and e.get("outcome") == "found"):
            sent.discard(cid)
        elif e.get("kind") in ("entry_error", "entries_blocked"):
            sent.add(cid)
    return sent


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


def unresolved(repo: str, token: str, run_id: str, day: date, get=_get) -> set[str]:
    base = f"{API}/repos/{repo}/actions"
    since = urllib.parse.quote(f">={day - timedelta(days=1)}")
    page = json.loads(get(f"{base}/workflows/{WORKFLOW}/runs?per_page=100&created={since}", token))
    runs = page["workflow_runs"]
    if page.get("total_count", len(runs)) > len(runs):
        raise RuntimeError("more runs than one page")
    lost: set[str] = set()
    for r in sorted(runs, key=lambda r: r["created_at"]):
        if str(r["id"]) == str(run_id) or r.get("display_title") not in ("run", "scheduled") or r["status"] in ("queued", "pending", "waiting", "requested"):
            continue
        if r["status"] != "completed":
            raise RuntimeError(f"run {r['id']} is still {r['status']}")
        name = f"paper-log-{r['id']}"
        found = [a for a in json.loads(get(f"{base}/runs/{r['id']}/artifacts", token))["artifacts"] if a["name"] == name and not a.get("expired")]
        if not found:
            jobs = json.loads(get(f"{base}/runs/{r['id']}/jobs", token))["jobs"]
            if any(st.get("name", "").startswith("Run the paper session") and st.get("conclusion") != "skipped" for j in jobs for st in j.get("steps") or []) \
                    or any(j.get("runner_id") and not j.get("steps") for j in jobs):
                raise RuntimeError(f"run {r['id']} worked and left no log")
            continue                                # cancelled while it waited: it never sent anything
        with zipfile.ZipFile(io.BytesIO(get(f"{base}/artifacts/{found[0]['id']}/zip", token))) as z:
            text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".jsonl"))
        ids = open_ids(text.splitlines(), day)
        lost = {c for c in lost if c not in _found(text, day)} | ids
    return lost


def _found(text: str, day: date) -> set[str]:
    out = set()
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("kind") == "order_resolved" and e.get("outcome") == "found":
            out.add(str(e.get("order")))
    return out
