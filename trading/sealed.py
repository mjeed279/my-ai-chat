"""Logs that only the owner and the bot's own jobs can read.

The artifacts of a public repository can be downloaded by anybody, and the runner's log holds the paper
account: orders, quantities, prices, profit. The next run needs that log (``run_journal.py``), so it cannot
simply be left out. It is uploaded sealed: encrypted and authenticated with keys made from the paper secret,
which the jobs have anyway and the repository never shows.

Standard library only, because these jobs install nothing: the key stream is HMAC-SHA256 over a random
nonce and a counter, and a second HMAC over nonce and text is checked before anything is decrypted. One
that does not fit raises ``ValueError``: a damaged log, never a readable one.

    python -m trading.sealed paper-log.jsonl              # writes paper-log.jsonl.sealed
    python -m trading.sealed --open paper-log.jsonl.sealed    # the owner, with ALPACA_PAPER_SECRET set; not on GitHub
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import secrets
import sys

HEAD = b"myai-sealed-1\n"


def _keys(secret: str) -> tuple[bytes, bytes]:
    if not secret:
        raise ValueError("no secret to seal with")
    return tuple(hmac.new(secret.encode(), b"myai log " + what, hashlib.sha256).digest() for what in (b"text", b"proof"))


def _stream(key: bytes, nonce: bytes, n: int) -> bytes:
    base = hmac.new(key, nonce, hashlib.sha256)
    out = bytearray()
    for i in range((n + 31) // 32):
        h = base.copy()
        h.update(i.to_bytes(8, "big"))
        out += h.digest()
    return bytes(out[:n])


def _xor(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def seal(data: bytes, secret: str) -> bytes:
    text, proof = _keys(secret)
    nonce = secrets.token_bytes(16)
    body = nonce + _xor(data, _stream(text, nonce, len(data)))
    return HEAD + hmac.new(proof, HEAD + body, hashlib.sha256).digest() + body


def unseal(blob: bytes, secret: str) -> bytes:
    text, proof = _keys(secret)
    if not blob.startswith(HEAD) or len(blob) < len(HEAD) + 48:
        raise ValueError("not a sealed log")
    tag, body = blob[len(HEAD):len(HEAD) + 32], blob[len(HEAD) + 32:]
    if not hmac.compare_digest(tag, hmac.new(proof, HEAD + body, hashlib.sha256).digest()):
        raise ValueError("a sealed log that was changed, or another secret")
    return _xor(body[16:], _stream(text, body[:16], len(body) - 16))


def read(members: dict[str, bytes], secret: str | None = None) -> str:
    """The log among an artifact's files {name: content}: sealed or, from before 2026-12-25, plain."""
    secret = os.environ.get("ALPACA_PAPER_SECRET", "") if secret is None else secret
    return "".join(unseal(b, secret).decode() if n.endswith(".sealed") else b.decode() for n, b in members.items() if n.endswith((".jsonl", ".sealed")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--open", action="store_true")
    a = ap.parse_args(argv)
    secret = os.environ.get("ALPACA_PAPER_SECRET", "")
    if a.open:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise SystemExit("refused: this log would be public")
        with open(a.file, "rb") as f:
            sys.stdout.write(unseal(f.read(), secret).decode())
        return 0
    if not os.path.exists(a.file):
        print("no log to seal")
        return 0
    with open(a.file, "rb") as f:
        blob = seal(f.read(), secret)
    with open(a.file + ".sealed", "wb") as f:
        f.write(blob)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
