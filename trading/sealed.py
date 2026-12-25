"""Logs that only the owner and the bot's own jobs can read.

The artifacts of a public repository can be downloaded by anybody, and the runner's log holds the paper
account: orders, quantities, prices, profit. The next run needs that log (``run_journal.py``), so it cannot
simply be left out. It is uploaded sealed: encrypted and authenticated with keys made from ``MYAI_LOG_KEY``, a
secret of its own that opens nothing else. The broker's secret is refused as a key: one leaked log key must not
be a way into the account, and a new broker secret must not close the old logs. Logs from before that
(``myai-sealed-1``, 90 days) were sealed with keys derived from the paper secret; they can still be read, never written.
Without a good key nothing is uploaded, the job is red and no entry is allowed.

Standard library only, because these jobs install nothing: the key stream is HMAC-SHA256 over a random
nonce and a counter, and a second HMAC over nonce and text is checked before anything is decrypted. One
that does not fit raises ``ValueError``: a damaged log, never a readable one.

    python -m trading.sealed paper-log.jsonl              # writes paper-log.jsonl.sealed
    python -m trading.sealed --open paper-log.jsonl.sealed    # the owner, with MYAI_LOG_KEY set; not on GitHub
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import secrets
import sys

OLD, HEAD = b"myai-sealed-1\n", b"myai-sealed-2\n"


def log_key(env=None) -> str:
    """The secret for logs and fingerprints, or ``ValueError``. It says what is wrong, never what the key is."""
    env = os.environ if env is None else env
    key = env.get("MYAI_LOG_KEY", "")
    if len(key) < 32 or len(set(key)) < 10:
        raise ValueError("MYAI_LOG_KEY is missing or too short: 32 random characters or more")
    if any(v and (key in v or len(v) >= 8 and v in key) for v in (env.get(n, "") for n in ("ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET"))):
        raise ValueError("MYAI_LOG_KEY must not be a key of the broker")
    return key


def _keys(secret: str, head: bytes = HEAD) -> tuple[bytes, bytes]:
    if not secret:
        raise ValueError("no secret to seal with")
    return tuple(hmac.new(secret.encode(), (b"myai log " if head == OLD else b"myai log 2 ") + what, hashlib.sha256).digest() for what in (b"text", b"proof"))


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
    head = blob[:len(HEAD)]
    if head not in (OLD, HEAD) or len(blob) < len(HEAD) + 48:
        raise ValueError("not a sealed log")
    text, proof = _keys(secret, head)
    tag, body = blob[len(HEAD):len(HEAD) + 32], blob[len(HEAD) + 32:]
    if not hmac.compare_digest(tag, hmac.new(proof, head + body, hashlib.sha256).digest()):
        raise ValueError("a sealed log that was changed, or another secret")
    return _xor(body[16:], _stream(text, body[:16], len(body) - 16))


def read(members: dict[str, bytes], secret: str | None = None) -> str:
    """The log among an artifact's files {name: content}: sealed or, from before 2026-12-25, plain."""
    key = lambda b: secret if secret is not None else os.environ.get("ALPACA_PAPER_SECRET", "") if b.startswith(OLD) else log_key()  # noqa: E731
    return "".join(unseal(b, key(b)).decode() if n.endswith(".sealed") else b.decode() for n, b in members.items() if n.endswith((".jsonl", ".sealed")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--open", action="store_true")
    a = ap.parse_args(argv)
    if a.open:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise SystemExit("refused: this log would be public")
        with open(a.file, "rb") as f:
            sys.stdout.write(read({".sealed": f.read()}))
        return 0
    if not os.path.exists(a.file):
        print("no log to seal")
        return 0
    with open(a.file, "rb") as f:
        blob = seal(f.read(), log_key())
    with open(a.file + ".sealed", "wb") as f:
        f.write(blob)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
