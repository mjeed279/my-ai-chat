"""Two things code can enforce about a registered judgement, and what it cannot.

``reviewed``: a lock needs a public comment with the line ``APPROVE <registration> <digest>``,
the digest being that of the exact files. GitHub itself records which application wrote a
comment, and that cannot be chosen by the writer: what Claude posts is marked ``claude``. Only a comment
posted by ChatGPT's own connector, or by the owner by hand (no application), is accepted, and
only if it was never edited. Nothing secret is needed, and the file only names the comment.

``claim``: before a judgement is computed it takes the tag ``judged-<registration>`` in the
repository. GitHub creates a tag once, so a second judgement is refused on any machine, whatever
happened to local files. Every unclear answer is a refusal. Judging again needs the owner to
delete the tag, which leaves a trace.

What no code here can do: stop somebody with the data from computing profits with his own copy
of these files, or tell what the owner read before he approved. So a result counts only from a public run that shows the lock and the tag.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request

REPO, OWNER, REVIEWER_APPS = "mjeed279/my-ai-chat", "mjeed279", ("chatgpt-codex-connector",)


class NotLocked(SystemExit):
    pass


def digest_of(files: dict[str, str]) -> str:
    """One fingerprint for the whole list {path: sha256}."""
    return hashlib.sha256("".join(f"{p} {h}\n" for p, h in sorted(files.items())).encode()).hexdigest()


def read_comment(number: int) -> dict:
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{REPO}/issues/comments/{number}", headers=h), timeout=30) as r:
        return json.load(r)


def reviewed(lock: dict, registration: str) -> None:
    number = (lock.get("review") or {}).get("comment")
    if type(number) is not int:
        raise NotLocked("not locked: no approval comment is named")
    try:
        c = read_comment(number)
        app, who = c["performed_via_github_app"], c["user"]["login"]    # a missing field is not "no application"
        body, same = str(c["body"]), c["created_at"] == c["updated_at"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise NotLocked(f"not locked: the approval could not be read ({type(e).__name__})") from None
    if who != OWNER or not (app is None or app.get("slug") in REVIEWER_APPS):
        raise NotLocked("not locked: the approval was not written by the reviewer or the owner")
    if not same:
        raise NotLocked("not locked: the approval was edited after it was written")
    if f"APPROVE {registration} {digest_of(lock.get('sha256', {}))}" not in [x.strip(" `\t") for x in body.splitlines()]:
        raise NotLocked("not locked: the approval is not for these files")


def create_ref(token: str, ref: str, sha: str) -> int:
    q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/git/refs", json.dumps({"ref": ref, "sha": sha}).encode(),
                               {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, method="POST")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def claim(registration: str) -> None:
    """Takes the only permission to judge. A lost answer counts as taken."""
    repo, token, sha = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "GITHUB_SHA"))
    if repo != REPO or not (token and sha):                     # a copy of the repository has no tags of its own to take
        raise NotLocked(f"a judgement runs only on GitHub in {REPO}, where its tag can be taken")
    try:
        code = create_ref(token, f"refs/tags/judged-{registration}", sha)
    except OSError as e:
        raise NotLocked(f"the tag could not be confirmed ({type(e).__name__}): not judged") from None
    if code != 201:
        raise NotLocked("this registration has already been judged" if code == 422 else f"the tag was refused ({code}): not judged")
