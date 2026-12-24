"""What may leave the job. This repository is public: its branches, its job logs and its step summaries
can be read by anybody. Raw orders, executions, quantities, prices, money and other clients' ids stay in
memory. What is published is a verdict, codes, counts, times, and one SHA-256 of the raw records: the
owner can read the same records from the broker again and see that they give the same number.

Everything here is a list of what is allowed. A field that nobody thought of is refused, not published.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

# lines of our own logs: when, what, and why; no order id, amount or price
EVENT = frozenset(("t", "kind", "reason", "status", "no_stop_s", "bare_s", "seconds", "from", "to", "bars", "bars_live", "bars_over_45s", "bar_delay_s_p50", "bar_delay_s_p90",
                   "bar_delay_s_max", "sessions", "blocked", "blind"))
VERDICT = frozenset(("day", "commits", "runs", "eligible", "no_session", "reasons", "open", "close", "entries_blocked", "workflow", "id", "title", "conclusion"))
RESULT = frozenset(("day", "matched", "reasons", "executions", "positions", "others", "states", "raw_sha256", "config_commit"))
WORD = re.compile(r"[A-Za-z][A-Za-z_ ]{0,79}")          # a reason in a log line is one of our own words, never a number or a text of the broker
STATES = frozenset(("new", "accepted", "held", "filled", "partially_filled", "canceled", "expired", "rejected", "replaced", "suspended", "pending_new", "pending_cancel", "pending_replace", "done_for_day",
                    "stopped", "calculated", "accepted_for_bidding"))
# every reason of ``matching.match`` as a code. A new text without a line here becomes "other".
CODES = (("execution_id", r"^execution .*: no id"), ("execution_order_unknown", r"^execution .*its order"), ("execution_does_not_fit", r"^execution .*does not fit"),
         ("execution_time", r"^execution .*(outside the life|of another day)"), ("execution_missing", r"^order .*(an execution is missing|executions give)"),
         ("average_price", r"^order .*average price"), ("order_state", r"^order .* with .* of "), ("confirmed_order_missing", r"broker does not show it$"),
         ("order_not_logged", r"no log names$"), ("entry_logged_twice", r"logged as \d+ entries$"), ("entry_not_at_broker", r"a logged entry the broker does not show$"),
         ("entry_differs", r"the log says .*the broker (?!.s)"), ("entry_not_logged", r"without its line in the log$"), ("still_open", r"still open$"),
         ("closed_by_another_client", r"^another client closed"), ("exposure_unknown", r"^exposure cannot be computed"), ("exposure_not_logged", r"no exposure record of it$"),
         ("exposure_without_position", r"^exposure record "), ("exposure_differs", r"the broker's records give"), ("without_a_stop", r"s without a stop$"),
         ("config_unknown", r"^config"), ("order_twice", r"^order .*listed twice"))


class Private(ValueError):
    """Something that is not on the list was about to be published."""


def event(e: dict) -> dict:
    out = {}
    for k in EVENT & set(e):
        v = e[k]
        if k in ("t", "from", "to"):
            v = str(v)[:40]
        elif k in ("kind", "reason", "status"):
            v = v if isinstance(v, str) and WORD.fullmatch(v) else "not shown"
        elif k == "blocked":
            v = [x if isinstance(x, str) and WORD.fullmatch(x) else "not shown" for x in v] if isinstance(v, list) else bool(v)
        elif not isinstance(v, (int, float, bool)) and v is not None:
            continue
        out[k] = v
    return out


def result(r: dict, raw=None) -> dict:
    """A matching without the numbers of the account: ``others`` is how many, a reason is its code."""
    codes = sorted({next((c for c, p in CODES if re.search(p, w)), "other") for w in r["reasons"]})
    return {"day": r["day"], "matched": r["matched"], "reasons": codes, "executions": r["executions"], "positions": r["positions"], "others": len(r["others"]),
            "states": {k if k in STATES else "other": v for k, v in r["states"].items()}, **({} if raw is None else {"raw_sha256": digest(raw)}),
            **({"config_commit": r["config_commit"]} if "config_commit" in r else {})}


def digest(raw) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def check(folder: str, data: dict) -> dict:
    """Raises unless ``data`` is one of the two shapes that may be published."""
    def only(x, allowed, where):
        if not isinstance(x, dict) or set(x) - allowed:
            raise Private(f"{where}: {sorted(set(x) - allowed) if isinstance(x, dict) else type(x).__name__}")
    if folder == "sessions":
        only(data, {"verdict", "logs", "logs_sha256"}, "session")
        only(data["verdict"], VERDICT, "verdict")
        for r in data["verdict"].get("runs", []):
            only(r, VERDICT, "run")
        for name, rows in data.get("logs", {}).items():
            for e in rows or []:
                only(e, EVENT, "event")
                if event(e) != e:
                    raise Private(f"{name}: a {e.get('kind')} line")
    elif folder == "matching":
        only(data, {"result"}, "matching")
        r = data["result"]
        only(r, RESULT, "result")
        if type(r["others"]) is not int or set(r["reasons"]) - {c for c, _ in CODES} - {"other"} or set(r["states"]) - STATES - {"other"}:
            raise Private("result: more than codes and counts")
    else:
        raise Private(f"unknown folder {folder}")
    return data


def on_github() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"
