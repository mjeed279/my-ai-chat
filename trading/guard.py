"""Paper-only lock. Any broker adapter must call ``assert_paper`` before connecting.

The owner's standing rule: no real money. This module refuses live endpoints and
live-looking keys, and the refusal is covered by tests/trading/test_guard.py.
"""

from __future__ import annotations

from urllib.parse import urlparse

PAPER_HOSTS = {"paper-api.alpaca.markets"}


class LiveTradingBlocked(RuntimeError):
    pass


def assert_paper(base_url: str, key_id: str | None = None) -> str:
    u = urlparse(base_url or "")
    if u.scheme != "https" or u.hostname not in PAPER_HOSTS or u.username or u.port not in (None, 443):
        raise LiveTradingBlocked(f"refusing non-paper trading endpoint: {base_url!r}")
    if key_id is not None and not key_id.startswith("PK"):
        raise LiveTradingBlocked("refusing a key that is not an Alpaca paper key (paper keys start with PK)")
    return base_url
