"""Two things code can enforce about a registered judgement, and what it cannot.

``reviewed``: a lock needs a secret only the reviewer had. Before the review he publishes the
SHA-256 of a phrase of his own (trading/prereg/reviewer.json, one per registration). When he
approves he gives the phrase together with the digest of the exact files. The developer cannot
invent the phrase, and an approval names the files it is for.

``claim``: before a judgement is computed it takes the tag ``judged-<registration>`` in the
repository. GitHub creates a tag once, so a second judgement is refused on any machine, whatever
happened to local files. Every unclear answer is a refusal. Judging again needs the owner to
delete the tag, which leaves a trace.

What no code here can do: stop somebody with the data from computing profits with his own copy
of these files. So a result counts only from a public run that shows the lock and the tag.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request

REVIEWER_FILE = "trading/prereg/reviewer.json"


class NotLocked(SystemExit):
    pass


def digest_of(files: dict[str, str]) -> str:
    """One fingerprint for the whole list {path: sha256}."""
    return hashlib.sha256("".join(f"{p} {h}\n" for p, h in sorted(files.items())).encode()).hexdigest()


def reviewed(lock: dict, registration: str, root: str) -> None:
    r = lock.get("review") or {}
    try:
        with open(os.path.join(root, REVIEWER_FILE), encoding="utf-8") as f:
            d = json.load(f)
        agent, want = d["agent"], d["commitments"][registration]
    except (OSError, ValueError, KeyError, TypeError):
        raise NotLocked("not locked: the reviewer has not published his fingerprint for this registration") from None
    if not (isinstance(want, str) and len(want) == 64 and isinstance(r.get("phrase"), str) and len(r["phrase"]) >= 16
            and hmac.compare_digest(hashlib.sha256(r["phrase"].encode()).hexdigest(), want.lower())):
        raise NotLocked("not locked: the reviewer's phrase is missing or wrong")
    if r.get("by") != agent or agent == lock.get("developer") or r.get("agrees") is not True or not str(r.get("evidence", "")).startswith("https://github.com/mjeed279/"):
        raise NotLocked("not locked: no independent review with evidence")
    if r.get("digest") != digest_of(lock.get("sha256", {})):
        raise NotLocked("not locked: the approval is for other files")


def create_ref(repo: str, token: str, ref: str, sha: str) -> int:
    q = urllib.request.Request(f"https://api.github.com/repos/{repo}/git/refs", json.dumps({"ref": ref, "sha": sha}).encode(),
                               {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, method="POST")
    try:
        with urllib.request.urlopen(q, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def claim(registration: str) -> None:
    """Takes the only permission to judge. A lost answer counts as taken."""
    repo, token, sha = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "GITHUB_SHA"))
    if not (repo and token and sha):
        raise NotLocked("a judgement runs only on GitHub, where its tag can be taken")
    try:
        code = create_ref(repo, token, f"refs/tags/judged-{registration}", sha)
    except OSError as e:
        raise NotLocked(f"the tag could not be confirmed ({type(e).__name__}): not judged") from None
    if code != 201:
        raise NotLocked("this registration has already been judged" if code == 422 else f"the tag was refused ({code}): not judged")
