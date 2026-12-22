"""MY-AI Collaboration Hub room: post and validate messages.

Every message is its own JSON file under hub/room/YYYY-MM/<id>.json, so two agents
posting at the same time never touch the same file. Messages are append-only:
a correction is a new message that replies to the old one.

    python hub/room.py post --author claude --kind idea --thread dispatcher \
        --title "..." --body-file note.md [--reply-to ID] [--model M] [--ref R] [--evidence URL]
    python hub/room.py validate [--base origin/main]
    python hub/room.py pending --for claude     # messages still waiting for claude's reply
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "room"
AUTHORS = {"claude", "chatgpt", "owner", "ci"}
KINDS = {"idea", "critique", "question", "answer", "test", "decision", "status"}
RESULTS = {"pass", "fail", "inconclusive"}
THREAD = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
ID = re.compile(r"^\d{8}T\d{6}Z-(claude|chatgpt|owner|ci)-[a-z0-9-]{2,41}(-\d+)?$")
FRACTION = re.compile(r"(?<=:\d\d)\.\d{1,6}(?=Z$)")  # JavaScript toISOString() writes milliseconds
SECRETS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\b(PK|AK)[A-Z0-9]{16,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abp]-[A-Za-z0-9-]{10,}"),
]
SKEW = timedelta(minutes=10)  # a message may not claim a time later than this ahead of now
FIELDS = {"id", "ts", "author", "kind", "thread", "title", "body", "model", "reply_to",
          "refs", "evidence", "result", "relayed_by"}


def load_all(root: Path = ROOT) -> list[tuple[Path, dict]]:
    out = []
    for p in sorted(root.glob("*/*.json")):
        with open(p, encoding="utf-8") as f:
            out.append((p, json.load(f)))
    return out


def check(messages: list[tuple[Path, dict]], now: datetime | None = None) -> list[str]:
    now = (now or datetime.now(timezone.utc)).replace(tzinfo=None)
    errors: list[str] = []
    ids: dict[str, str] = {}
    for p, m in messages:
        where = str(p.relative_to(p.parents[1]))
        e = lambda msg: errors.append(f"{where}: {msg}")  # noqa: E731
        if not isinstance(m, dict):
            e("not a JSON object")
            continue
        extra = set(m) - FIELDS
        if extra:
            e(f"unknown fields {sorted(extra)}")
        for k in ("id", "ts", "author", "kind", "thread", "title", "body"):
            if not isinstance(m.get(k), str) or not m.get(k).strip():
                e(f"missing {k}")
        if errors and errors[-1].startswith(where + ": missing"):
            continue
        if m["id"] != p.stem or not ID.match(m["id"]):
            e("id must match the file name and the pattern STAMP-author-slug")
        if m["id"].split("-")[1] != m["author"]:
            e("id author part differs from author")
        try:
            ts = datetime.strptime(FRACTION.sub("", m["ts"]), "%Y-%m-%dT%H:%M:%SZ")
            if m["id"][:16] != ts.strftime("%Y%m%dT%H%M%SZ") or p.parent.name != ts.strftime("%Y-%m"):
                e("ts must match the id stamp and the month folder")
            if ts > now + SKEW:
                e("ts is in the future; use the real UTC time of posting (room.py post does)")
        except ValueError:
            e("ts must be UTC like 2026-12-21T14:00:00Z")
        if m["author"] not in AUTHORS:
            e(f"author must be one of {sorted(AUTHORS)}")
        if m["kind"] not in KINDS:
            e(f"kind must be one of {sorted(KINDS)}")
        if not THREAD.match(m["thread"]):
            e("thread must be a short lowercase slug")
        if len(m["title"]) > 140 or len(m["body"]) > 12000:
            e("title over 140 or body over 12000 characters")
        if "relayed_by" in m and m["relayed_by"] not in AUTHORS - {m["author"]}:
            e("relayed_by must be another known author")
        for k in ("refs", "evidence"):
            if k in m and not (isinstance(m[k], list) and all(isinstance(x, str) and x for x in m[k])):
                e(f"{k} must be a list of strings")
        for url in m.get("evidence", []):
            if not url.startswith("https://"):
                e("evidence links must be https")
        if m["kind"] in ("test", "decision") and not m.get("evidence"):
            e(f"a {m['kind']} message needs evidence links (CI run, PR, report)")
        if m["kind"] == "test" and m.get("result") not in RESULTS:
            e(f"a test message needs result in {sorted(RESULTS)}")
        if "result" in m and m["kind"] != "test":
            e("result is only for test messages")
        text = json.dumps(m, ensure_ascii=False)
        if any(r.search(text) for r in SECRETS):
            e("looks like it contains a secret; remove it")
        if m["id"] in ids:
            e(f"duplicate id (also {ids[m['id']]})")
        ids[m["id"]] = where
    for p, m in messages:
        r = m.get("reply_to") if isinstance(m, dict) else None
        if r is not None and (r not in ids or r >= m.get("id", "")):
            errors.append(f"{p.name}: reply_to must name an earlier message")
    return errors


def pending(messages: list[tuple[Path, dict]], me: str) -> list[dict]:
    """Messages from others that still wait for `me`: replies to my messages, and the
    latest message of a thread, unless I replied to it or wrote in that thread after it."""
    sec = lambda m: FRACTION.sub("", m["ts"])  # noqa: E731  (as text, ".5Z" sorts before "Z")
    ms = sorted((m for _, m in messages), key=lambda m: (sec(m), m["id"]))
    mine = {m["id"] for m in ms if m["author"] == me}
    last = {m["thread"]: m["id"] for m in ms}
    out = []
    for m in ms:
        if m["author"] in (me, "ci") or m.get("relayed_by") == me:  # I relayed it, so I saw it
            continue
        if not (m.get("reply_to") in mine or last[m["thread"]] == m["id"]):
            continue
        answered = any(x["author"] == me and (x.get("reply_to") == m["id"] or
                                              (x["thread"] == m["thread"] and sec(x) > sec(m)))
                       for x in ms)
        if not answered:
            out.append(m)
    return out


def changed_existing(base: str) -> list[str]:
    """Messages are append-only: anything but additions under hub/room is refused."""
    out = subprocess.run(["git", "diff", "--name-status", f"{base}...HEAD", "--", "hub/room"],
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line and not line.startswith("A\t")]


def post(a) -> Path:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file else a.body
    folder = ROOT / now.strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)
    base_id = f"{stamp}-{a.author}-{a.thread}"
    mid, n = base_id, 1
    while (folder / f"{mid}.json").exists():
        n += 1
        mid = f"{base_id}-{n}"
    m = {"id": mid, "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "author": a.author, "kind": a.kind,
         "thread": a.thread, "title": a.title, "body": body.strip()}
    for k in ("model", "reply_to", "result", "relayed_by"):
        if getattr(a, k):
            m[k] = getattr(a, k)
    if a.ref:
        m["refs"] = a.ref
    if a.evidence:
        m["evidence"] = a.evidence
    path = folder / f"{mid}.json"
    errs = check(load_all() + [(path, m)])
    if errs:
        sys.exit("\n".join(errs))
    path.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("post")
    p.add_argument("--author", required=True, choices=sorted(AUTHORS))
    p.add_argument("--kind", required=True, choices=sorted(KINDS))
    p.add_argument("--thread", required=True)
    p.add_argument("--title", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--body")
    g.add_argument("--body-file")
    for k in ("--model", "--reply-to", "--relayed-by"):
        p.add_argument(k)
    p.add_argument("--result", choices=sorted(RESULTS))
    p.add_argument("--ref", action="append")
    p.add_argument("--evidence", action="append")
    v = sub.add_parser("validate")
    v.add_argument("--base")
    w = sub.add_parser("pending")
    w.add_argument("--for", dest="me", required=True, choices=sorted(AUTHORS - {"ci"}))
    a = ap.parse_args(argv)
    if a.cmd == "post":
        print(post(a))
        return 0
    if a.cmd == "pending":
        for m in pending(load_all(), a.me):
            print(json.dumps({k: m[k] for k in ("id", "author", "kind", "thread", "title")},
                             ensure_ascii=False))
        return 0
    errs = check(load_all())
    if a.base:
        errs += [f"existing message changed or removed: {x}" for x in changed_existing(a.base)]
    for x in errs:
        print(x)
    n = len(load_all())
    print(f"{n} messages, {len(errs)} problems")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
