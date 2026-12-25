"""What may leave the job. This repository is public: its branches, its job logs and its step summaries
can be read by anybody. Raw orders, executions, quantities, prices, money and other clients' ids stay in
memory. What is published is a verdict, codes, counts, times, and a keyed fingerprint (HMAC) of the raw
records: the owner, who holds the key, can read the same records from the broker again and see that they
give the same number. A plain hash would not do: a quiet day has so few unknown digits that they can be
tried one by one.

Everything here is a list of what is allowed, by name AND by form. What nobody thought of is refused.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys

from .sealed import log_key

# lines of our own logs: when, what, and why; no order id, amount or price
EVENT = frozenset(("t", "kind", "reason", "status", "no_stop_s", "bare_s", "seconds", "from", "to", "bars", "bars_live", "bars_over_45s", "bar_delay_s_p50", "bar_delay_s_p90",
                   "bar_delay_s_max", "sessions", "blocked", "blind"))
VERDICT = frozenset(("day", "commits", "traded", "runs", "eligible", "no_session", "reasons", "open", "close", "entries_blocked", "counted"))
# the lines that tell how the process ran. When it traded is left out: a time to the second beside public quotes is nearly a price
RUNNING = frozenset(("alive", "handoff", "session_end", "warm_up", "wait_open", "closed", "disabled", "account", "entries_blocked", "entries_unblocked", "broker_outage", "broker_back", "internal_error",
                     "data_error", "leftover_position", "emergency_stop", "manual_flatten", "resume"))
TITLES = r"run|scheduled|flatten|resume|broker-check|not shown"
RESULT = frozenset(("day", "matched", "reasons", "executions", "positions", "others", "states", "raw_hmac", "config_commit"))
WORD = re.compile(r"[A-Za-z][A-Za-z_ ]{0,79}")          # a reason in a log line is one of our own words, never a number or a text of the broker
STATES = frozenset(("new", "accepted", "held", "filled", "partially_filled", "canceled", "expired", "rejected", "replaced", "suspended", "pending_new", "pending_cancel", "pending_replace", "done_for_day",
                    "stopped", "calculated", "accepted_for_bidding"))
TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)?|\d{4}-\d\d-\d\d")
_T, _N = r"\d{4}-\d\d-\d\dT[\d:.]+(Z|\+00:00)?", r"\d{1,6}(\.\d{1,3})?"
# every sentence that ``session.judge`` may give as its reason
SENTENCES = [re.compile(p) for p in (
    r"the exchange was closed", r"\d+ versions of the code ran in one session", rf"runner silent for \d+ s from {_T}", rf"closer not watching for \d+ s from {_T}",
    r"the runner never ended the session", r"exposure breach: \d{1,6}(\.\d{1,6})?", r"exposure (breach|unknown)", r"the number of trades is not known", r"\d+ trades and \d+ exposure records", r"\d{1,2} decisions (differ from the replay|undecided)",
    r"the decisions of the bot are not all readable", rf"[a-z_]{{1,40}} at {_T}",
    r"paper-(trading|closer)\.yml \d+: (emergency stop|[a-z_]{1,20}|None|started again \(attempt \S{1,5}\): an earlier log may be hidden|ran the code of [\w./+@-]{1,100}"
    r"|an empty log|a damaged log|worked and left (no|\d+) logs?)")]
# every reason of ``matching.match`` as a code. A new text without a line here becomes "other".
CODES = (("execution_id", r"^execution .*: no id"), ("execution_order_unknown", r"^execution .*its order"), ("execution_does_not_fit", r"^execution .*does not fit"),
         ("execution_time", r"^execution .*(outside the life|of another day)"), ("execution_missing", r"^order .*(an execution is missing|executions give)"),
         ("average_price", r"^order .*average price"), ("order_state", r"^order .* with .* of "), ("confirmed_order_missing", r"broker does not show it$"),
         ("order_not_logged", r"no log names$"), ("entry_logged_twice", r"logged as \d+ entries$"), ("entry_not_at_broker", r"a logged entry the broker does not show$"),
         ("entry_differs", r"the log says .*the broker (?!.s)"), ("entry_not_logged", r"without its line in the log$"), ("still_open", r"still open$"),
         ("closed_by_another_client", r"^another client closed"), ("exposure_unknown", r"^exposure cannot be computed"), ("exposure_not_logged", r"no exposure record of it$"),
         ("exposure_without_position", r"^exposure record "), ("exposure_differs", r"the broker's records give"), ("without_a_stop", r"s without a stop$"),
         ("config_unknown", r"^config"), ("no_runs", r"^no run "), ("logs_lost", r"logs? cannot be read any more$"), ("order_twice", r"^order .*listed twice"))


class Private(ValueError):
    """Something that is not on the list was about to be published."""


def event(e: dict) -> dict:
    out = {}
    for k in EVENT & set(e):
        v = e[k]
        if k in ("t", "from", "to"):
            v = v if isinstance(v, str) and TIME.fullmatch(v) else "not shown"
        elif k in ("kind", "reason", "status"):
            v = v if isinstance(v, str) and WORD.fullmatch(v) else "not shown"
        elif k == "blocked":
            v = [x if isinstance(x, str) and WORD.fullmatch(x) else "not shown" for x in v] if isinstance(v, list) else bool(v)
        elif not isinstance(v, (int, float, bool)) and v is not None:
            continue
        out[k] = v
    return out


def lines(rows: list[dict]) -> list[dict]:
    return [event(e) for e in rows if e.get("kind") in RUNNING or str(e.get("kind")).startswith("closer_")]


def show(line: str) -> None:
    """Prints one line of a log. Where the output is public: only how the process runs, never what it traded."""
    if not on_github():
        print(line, flush=True)
        return
    for e in lines([json.loads(line)]):
        print(json.dumps(e), flush=True)


def result(r: dict, raw=None) -> dict:
    """A matching without the numbers of the account: ``others`` is how many, a reason is its code."""
    codes = sorted({next((c for c, p in CODES if re.search(p, w)), "other") for w in r["reasons"]})
    return {"day": r["day"], "matched": r["matched"], "reasons": codes, "executions": r["executions"], "positions": r["positions"], "others": len(r["others"]),
            "states": {k if k in STATES else "other": v for k, v in r["states"].items()}, **({} if raw is None else {"raw_hmac": seal(raw)}),
            **({"config_commit": r["config_commit"]} if "config_commit" in r else {})}


def seal(raw) -> dict[str, str]:
    """{part: HMAC-SHA256 of it}. The key is ``MYAI_LOG_KEY``, which only the owner and the job have and which opens
    nothing at the broker. Parts apart, because the logs are gone after 90 days and the broker's records are not."""
    try:
        return _seal(raw, log_key())
    except ValueError as e:
        raise Private(f"no key to seal the records with: {e}") from None


def fits(seals: dict | None, raw) -> bool:
    """Are these the records that were sealed? Also with the paper secret, which was the key until 2026-12-25."""
    old = os.environ.get("ALPACA_PAPER_SECRET", "")
    return bool(seals) and (seals == seal(raw) or bool(old) and seals == _seal(raw, old))


def _seal(raw, key: str) -> dict[str, str]:
    return {k: hmac.new(key.encode(), json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(), hashlib.sha256).hexdigest() for k, v in sorted(raw.items())}


def verdict(v: dict) -> dict:
    """A session's verdict with only sentences that we know; anything else is "not shown"."""
    known = lambda s: s if isinstance(s, str) and any(p.fullmatch(s) for p in SENTENCES) else "not shown"  # noqa: E731
    return {**v, **({"reasons": [known(s) for s in v["reasons"]]} if "reasons" in v else {}),
            **({"runs": [{**r, "title": r.get("title") if re.fullmatch(TITLES, str(r.get("title"))) else "not shown"} for r in v["runs"]]} if "runs" in v else {}),
            **({"entries_blocked": [[t, r if isinstance(r, str) and WORD.fullmatch(r) else "not shown"] for t, r in v["entries_blocked"]]} if "entries_blocked" in v else {})}


def guard(main):
    """Runs a tool. Where the log is public an exception shows its type only: its text may hold what the
    broker answered."""
    try:
        return main()
    except Exception as e:
        if not on_github():
            raise
        print(f"failed: {type(e).__name__} (the text is shown on the owner's machine only)", file=sys.stderr)
        return 1


def check(folder: str, data: dict) -> dict:
    """Raises unless ``data`` is one of the two shapes that may be published."""
    def only(x, allowed, where):
        if not isinstance(x, dict) or set(x) - allowed:
            raise Private(f"{where}: {sorted(set(x) - allowed) if isinstance(x, dict) else type(x).__name__}")

    def form(ok, where):
        if not ok:
            raise Private(f"{where}: not in the form that may be published")
    count = lambda x: type(x) is int and 0 <= x < 10 ** 6  # noqa: E731
    text = lambda p, x: isinstance(x, str) and re.fullmatch(p, x) is not None  # noqa: E731
    sealed = lambda x: isinstance(x, dict) and all(text(r"[a-z]{1,20}", k) and text(r"[0-9a-f]{64}", v) for k, v in x.items())  # noqa: E731
    when = lambda x: isinstance(x, str) and TIME.fullmatch(x) is not None  # noqa: E731
    if folder == "sessions":
        only(data, {"verdict", "logs", "logs_hmac"}, "session")
        v = data["verdict"]
        only(v, VERDICT, "verdict")
        form(verdict(v) == v and all(when(v[k]) for k in ("day", "open", "close") if k in v) and all(type(v[k]) is bool for k in ("eligible", "no_session") if k in v)
             and all(text(r"[0-9a-f]{1,40}", c) for k in ("commits", "traded") for c in v.get(k, [])) and all(when(t) for t, _ in v.get("entries_blocked", [])), "verdict")
        if "counted" in v:
            only(v["counted"], {"trades", "protected", "undecided"}, "counted")
            form(all(n is None or count(n) for n in v["counted"].values()), "counted")
        for r in v.get("runs", []):
            only(r, {"workflow", "id", "title", "conclusion"}, "run")
            form(text(r"[\w.-]{1,60}", r.get("workflow")) and type(r.get("id")) is int and text(TITLES, r.get("title")) and (r.get("conclusion") is None or text(r"[a-z_]{1,30}", r["conclusion"])), "run")
        form(sealed(data.get("logs_hmac", {})), "logs_hmac")
        for name, rows in data.get("logs", {}).items():
            form(text(r"paper-(trading|closer)\.yml:\d+", name), "log name")
            for e in rows or []:
                only(e, EVENT, "event")
                if event(e) != e:
                    raise Private(f"{name}: a {e.get('kind')} line")
    elif folder == "matching":
        only(data, {"result"}, "matching")
        r = data["result"]
        only(r, RESULT, "result")
        form(all(count(r[k]) for k in ("others", "executions", "positions")) and type(r["matched"]) is bool and when(r["day"]) and isinstance(r["reasons"], list) and isinstance(r["states"], dict)
             and all(count(n) for n in r["states"].values()) and sealed(r.get("raw_hmac", {})) and text(r"[0-9a-f]{0,40}", r.get("config_commit", "")), "result")
        if set(r["reasons"]) - {c for c, _ in CODES} - {"other"} or set(r["states"]) - STATES - {"other"}:
            raise Private("result: more than codes and counts")
    else:
        raise Private(f"unknown folder {folder}")
    return data


def on_github() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"
