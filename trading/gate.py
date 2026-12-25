"""Two things code can enforce about a registered judgement, and what it cannot.

``reviewed``: a lock needs a public comment that is the line ``APPROVE <registration> <digest>`` and nothing
else (a refusal may quote the line it refuses),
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
from datetime import datetime

REPO, OWNER, REVIEWER_APPS = "mjeed279/my-ai-chat", "mjeed279", ("chatgpt-codex-connector",)


class NotLocked(SystemExit):
    pass


class Unread(NotLocked):
    """The comment could not be read: nobody knows what it says."""


def write_json(path: str, x, **how) -> None:
    """All of it or nothing: a run that dies while writing leaves the earlier file as it was.
    NaN and Infinity are refused, because no reader could trust them."""
    part = f"{path}.part"
    with open(part, "w", encoding="utf-8") as f:
        json.dump(x, f, default=float, allow_nan=False, **how)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def digest_of(files: dict[str, str]) -> str:
    """One fingerprint for the whole list {path: sha256}."""
    return hashlib.sha256("".join(f"{p} {h}\n" for p, h in sorted(files.items())).encode()).hexdigest()


def read_comment(number: int) -> dict:
    h = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{REPO}/issues/comments/{number}", headers=h), timeout=30) as r:
        return json.load(r)


def written(number, owner: bool = True) -> tuple[str, datetime]:
    """(text, moment) of a public comment that the reviewer's application wrote (``owner``: or the owner
    by hand) and nobody edited since."""
    if type(number) is not int or number < 1:
        raise NotLocked("not locked: no approval comment is named")
    try:
        c = read_comment(number)
        app, who = c["performed_via_github_app"], c["user"]["login"]    # a missing field is not "no application"
        body, same = str(c["body"]), c["created_at"] == c["updated_at"]
        slug = None if app is None else app.get("slug", "")
        at = datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError("a moment without an offset")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Unread(f"not locked: the approval could not be read ({type(e).__name__})") from None
    if who != OWNER or not (slug in REVIEWER_APPS or owner and app is None):
        raise NotLocked("not locked: the approval was not written by the reviewer or the owner")
    if not same:
        raise NotLocked("not locked: the approval was edited after it was written")
    return body, at


def says(body: str, line: str) -> bool:
    """Is the comment this line and nothing else? Whoever refuses may quote what he refuses."""
    return body.strip(" `\t\r\n") == line


def reviewed(lock: dict, registration: str) -> tuple[str, datetime]:
    """The approval's text and moment, once it is known to approve exactly the files of this lock."""
    body, at = written((lock.get("review") or {}).get("comment"))
    if not says(body, f"APPROVE {registration} {digest_of(lock.get('sha256', {}))}"):
        raise NotLocked("not locked: the approval is not for these files")
    return body, at


def read_tag(registration: str) -> str | None:
    """The commit that took the permission to judge; None when nobody did. Raises ``Unread``."""
    q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/git/ref/tags/judged-{registration}", headers={"Accept": "application/vnd.github+json"})
    if os.environ.get("GITHUB_TOKEN"):
        q.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            x = json.load(r)
        if x["ref"] != f"refs/tags/judged-{registration}" or x["object"]["type"] != "commit":      # ``claim`` makes no other kind
            raise ValueError("another tag")
        return str(x["object"]["sha"])
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Unread(f"the tag could not be read ({e.code})") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unread(f"the tag could not be read ({type(e).__name__})") from None


def read_file(commit: str, path: str) -> bytes | None:
    """A file of the repository as it was at ``commit``; None when it was not there. Raises ``Unread``."""
    q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/contents/{path}?ref={commit}", headers={"Accept": "application/vnd.github.raw+json"})
    if os.environ.get("GITHUB_TOKEN"):
        q.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Unread(f"{path} could not be read at the tag ({e.code})") from None
    except OSError as e:
        raise Unread(f"{path} could not be read at the tag ({type(e).__name__})") from None


def read_tree(commit: str) -> dict[str, str]:
    """{path: git's sha of its content} of the whole repository at ``commit``. Raises ``Unread``."""
    q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/git/trees/{commit}?recursive=1", headers={"Accept": "application/vnd.github+json"})
    if os.environ.get("GITHUB_TOKEN"):
        q.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            x = json.load(r)
        if x["truncated"] is not False:
            raise ValueError("cut")
        return {e["path"]: e["sha"] for e in x["tree"] if e["type"] == "blob"}
    except urllib.error.HTTPError as e:
        raise Unread(f"the files at the tag could not be read ({e.code})") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unread(f"the files at the tag could not be read ({type(e).__name__})") from None


def create_ref(token: str, ref: str, sha: str) -> int:
    q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/git/refs", json.dumps({"ref": ref, "sha": sha}).encode(),
                               {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, method="POST")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def claim(registration: str) -> str:
    """Takes the only permission to judge and returns the commit that holds it. A lost answer counts as taken."""
    repo, token, sha = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "GITHUB_SHA"))
    if repo != REPO or not (token and sha):                     # a copy of the repository has no tags of its own to take
        raise NotLocked(f"a judgement runs only on GitHub in {REPO}, where its tag can be taken")
    try:
        code = create_ref(token, f"refs/tags/judged-{registration}", sha)
    except OSError as e:
        raise NotLocked(f"the tag could not be confirmed ({type(e).__name__}): not judged") from None
    if code != 201:
        raise NotLocked("this registration has already been judged" if code == 422 else f"the tag was refused ({code}): not judged")
    return sha
