"""Does what our logs say agree with what the broker executed, trade by trade?

Equal counts prove nothing. For one kept session (``session.py``) this reads the broker's orders and
every single execution of that day and checks:
  executions  each has its own id, once; its order is known; symbol, side, quantity and price agree
              with that order; its time is inside the life of the order; the running total adds up;
  orders      the executions add up to the filled quantity and the average price; a cancelled order
              keeps only what it filled, a rejected one nothing;
  logs        every order that we logged as confirmed exists, and every order with our prefix is
              named in our logs; quantity, side and price of each logged entry are the broker's;
  positions   built again from the executions: each starts and ends exactly where one exposure
              record says, that record's seconds without a stop come out the same, and all are closed.
Other clients' orders in the account are listed apart. If one of them closed shares of ours, the
session fails.

The kept session is never changed. The result is a second file, ``matching/<day>.json``. That branch and
the job's log are public, so only codes, counts and a keyed fingerprint of the raw rows leave the job
(``public.py``); ``--details`` prints the reasons in full on the owner's own machine and is refused on
GitHub. The logs come from the runs themselves, the symbol and the prefix from the configuration of the
commit that traded, not from today's. A day that does not match is a red job. ``counted`` is the only place that joins the two: a session counts
when its verdict is eligible AND its matching passed. No matching yet means it does not count.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from . import exposure, public, run_journal
from .paper import EPS, NY, AlpacaPaper, _http, build_book, to_local

ORDER = ("id", "client_order_id", "created_at", "submitted_at", "filled_at", "canceled_at", "expired_at", "failed_at", "replaced_at", "replaced_by", "replaces", "updated_at",
         "symbol", "side", "type", "order_class", "qty", "filled_qty", "filled_avg_price", "limit_price", "stop_price", "status")
FILL = ("id", "order_id", "symbol", "side", "qty", "price", "transaction_time", "type", "cum_qty", "leaves_qty", "order_status")
SLACK = timedelta(seconds=1)            # the broker rewrites submitted_at a moment after created_at
DEAD = ("rejected", "suspended")


def ts(s) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def num(x) -> float:
    v = float(x)
    if not math.isfinite(v):
        raise ValueError("not a number")
    return v


def way(side) -> int:
    return {"buy": 1, "sell": -1, "sell_short": -1}[side]


def slim(o: dict) -> dict:
    return {**{k: o.get(k) for k in ORDER}, "legs": [slim(x) for x in o.get("legs") or []]}


def match(day: str, prefix: str, symbol: str, orders: list[dict], fills: list[dict], events: list[dict]) -> dict:
    """``orders``: nested, everybody's, of the symbol since the book began. ``fills``: every raw
    execution of the account that day. ``events``: all log lines of the kept session."""
    why: list[str] = []
    flat, ours = {}, set()
    for o in orders:
        mine = str(o.get("client_order_id", "")).startswith(prefix + "-")
        for x in (o, *(o.get("legs") or [])):
            if x["id"] in flat:
                why.append(f"order {x['id']}: listed twice")
            flat[x["id"]] = x
            if mine or str(x.get("client_order_id", "")).startswith(prefix + "-"):
                ours.add(x["id"])
    fills = [f for f in fills if f.get("symbol") == symbol]
    seen, by = set(), {}
    for f in sorted(fills, key=lambda f: (ts(f["transaction_time"]), num(f.get("cum_qty") or 0))):
        name = f"execution {f.get('id')}"
        if not f.get("id") or f["id"] in seen:
            why.append(f"{name}: no id, or the same id twice")
            continue
        seen.add(f["id"])
        o = flat.get(f["order_id"])
        if o is None:
            why.append(f"{name}: its order {f['order_id']} is unknown")
            continue
        if o["symbol"] != f["symbol"] or way(o["side"]) != way(f["side"]) or num(f["qty"]) <= 0 or num(f["price"]) <= 0:
            why.append(f"{name}: symbol, side, quantity or price does not fit order {o['id']}")
        end = min((ts(o[k]) for k in ("canceled_at", "expired_at", "failed_at", "replaced_at") if o.get(k)), default=None)
        if ts(f["transaction_time"]) < ts(o.get("created_at") or o["submitted_at"]) - SLACK or (end and ts(f["transaction_time"]) > end + SLACK):
            why.append(f"{name}: outside the life of order {o['id']}")
        if ts(f["transaction_time"]).astimezone(NY).date().isoformat() != day:
            why.append(f"{name}: of another day")
        by.setdefault(o["id"], []).append(f)
    on = lambda o: any(o.get(k) and ts(o[k]).astimezone(NY).date().isoformat() == day for k in ("filled_at", "created_at", "submitted_at"))  # noqa: E731
    for i, o in flat.items():
        got, want, name = by.get(i, []), num(o.get("filled_qty") or 0), f"order {o.get('client_order_id')}"
        if not got and (want <= EPS or not on(o)):
            continue                                            # nothing executed, or not on this day
        total = 0.0
        for f in got:
            total += num(f["qty"])
            if f.get("cum_qty") is not None and abs(num(f["cum_qty"]) - total) > EPS:
                why.append(f"{name}: an execution is missing before {f['id']}")
        if abs(total - want) > EPS:
            why.append(f"{name}: executions give {total:g}, the order says {want:g}")
        elif want:
            avg = sum(num(f["qty"]) * num(f["price"]) for f in got) / total
            if abs(avg - num(o["filled_avg_price"])) > 1e-4:
                why.append(f"{name}: average price {avg:.6f}, the order says {o['filled_avg_price']}")
        if want > num(o["qty"]) + EPS or (o["status"] == "filled" and abs(want - num(o["qty"])) > EPS) or (o["status"] in DEAD and want > EPS):
            why.append(f"{name}: {o['status']} with {want:g} of {o['qty']}")

    # logs
    cids = {str(flat[i].get("client_order_id")): flat[i] for i in ours}
    named = {str(e.get("order")) for e in events if e.get("order")}
    for c in sorted({str(e["order"]) for e in events if e.get("kind") == "order_confirmed"} - set(cids)):
        why.append(f"{c}: we logged it as confirmed and the broker does not show it")
    for c, o in sorted(cids.items()):
        if c.startswith(prefix + "-") and on(o) and c not in named:
            why.append(f"{c}: the broker shows an order of ours that no log names")
    entries = {}
    for e in events:
        if e.get("kind") == "entry":
            entries.setdefault(str(e.get("order")), []).append(e)
    for c, es in sorted(entries.items()):
        o, e = cids.get(c), es[0]
        if len(es) != 1:
            why.append(f"{c}: logged as {len(es)} entries")
        if o is None:
            why.append(f"{c}: a logged entry the broker does not show")
        elif e.get("side") != way(o["side"]) or abs(num(e.get("filled_qty") or 0) - num(o.get("filled_qty") or 0)) > EPS or (e.get("fill_price") is None) != (o.get("filled_avg_price") is None) \
                or (e.get("fill_price") is not None and abs(num(e["fill_price"]) - num(o["filled_avg_price"])) > 1e-4):
            why.append(f"{c}: the log says {e.get('side')} {e.get('filled_qty')} at {e.get('fill_price')}, the broker {way(o['side'])} {o.get('filled_qty')} at {o.get('filled_avg_price')}")
    filled = {c for c, o in cids.items() if c.startswith(prefix + "-e-") and o["id"] in by}
    for c in sorted(filled - set(entries)):
        why.append(f"{c}: an executed entry without its line in the log")

    # positions
    mine = sorted(((ts(f["transaction_time"]), way(f["side"]) * num(f["qty"]), i) for i, fs in by.items() if i in ours for f in fs))
    spans, qty, start = [], 0.0, None
    for t, q, _ in mine:
        if abs(qty) < EPS:
            start = t
        qty += q
        if abs(qty) < EPS:
            spans.append((start, t))
            qty = 0.0
    if abs(qty) >= EPS:
        why.append(f"{qty:g} shares of ours are still open")
    parts: dict[str, list] = {}
    for f in fills:
        parts.setdefault(f["order_id"], []).append((to_local(f["transaction_time"]), way(f["side"]) * num(f["qty"]), num(f["price"])))
    today = [o for o in orders if any(x["id"] in by for x in (o, *(o.get("legs") or [])))]
    cuts = build_book(today, prefix, date.fromisoformat(day), parts).cuts if not why else []
    if cuts:
        why.append("another client closed shares of ours")
    again = exposure.report(today, prefix, max((t for t, _, _ in mine), default=ts(f"{day}T21:00:00+00:00")) + timedelta(seconds=1), (), {i: [(ts(f["transaction_time"]), way(f["side"]) * num(f["qty"])) for f in fs] for i, fs in by.items()})
    if again["status"] == "unknown":
        why.append(f"exposure cannot be computed again: {again['error']}")
    said = {}
    for e in events:
        if e.get("kind") == "exposure" and e.get("start") and e.get("end") and ts(e["end"]).astimezone(NY).date().isoformat() == day:
            said.setdefault((ts(e["start"]), ts(e["end"])), set()).add((e.get("status"), e.get("no_stop_s")))
    for a, b in sorted(set(spans) - set(said)):
        why.append(f"position {a.isoformat()} to {b.isoformat()}: no exposure record of it")
    for a, b in sorted(set(said) - set(spans)):
        why.append(f"exposure record {a.isoformat()} to {b.isoformat()}: the broker shows no such position")
    for x in again["positions"]:
        k = (ts(x["start"]), ts(x["end"]))
        ok = "breach" if x["start"] in again["breaches"] else "ok"
        if k in said and said[k] != {(ok, x["no_stop_s"])}:
            why.append(f"position {x['start']}: the log says {sorted(said[k], key=str)}, the broker's records give {ok} {x['no_stop_s']} s")
        if ok == "breach":
            why.append(f"position {x['start']}: {x['no_stop_s']} s without a stop")
    others = sorted({str(flat[i].get("client_order_id")) for i in by if i not in ours})
    return {"day": day, "matched": not why, "reasons": why, "executions": len(seen), "positions": len(spans), "others": others,
            "states": {s: sum(1 for i in ours if flat[i]["status"] == s and on(flat[i])) for s in sorted({flat[i]["status"] for i in ours if on(flat[i])})}}


def counted(sessions: dict[str, dict], matchings: dict[str, dict]) -> dict:
    """{day: verdict or matching result} -> the days that count, and why each other one does not."""
    out, no = [], {}
    for d in sorted(sessions):
        v, m = sessions[d], matchings.get(d)
        if v.get("day") != d or (m is not None and m.get("day") != d):
            no[d] = "a file about another day"
        elif v.get("eligible") is not True:
            no[d] = "not eligible"
        elif m is None:
            no[d] = "not matched with the broker yet"
        elif m.get("matched") is not True:
            no[d] = "the matching failed: " + "; ".join(m.get("reasons", []))[:200]
        else:
            out.append(d)
    return {"counted": out, "not_counted": no}


def activities(broker: AlpacaPaper, day: str) -> list[dict]:
    """Every raw execution of the account on that New York day."""
    d = date.fromisoformat(day)
    a, b = (datetime(x.year, x.month, x.day, tzinfo=NY).astimezone(timezone.utc) for x in (d, d + timedelta(days=1)))
    out, token = [], None
    for _ in range(200):
        q = urllib.parse.urlencode({"after": a.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": b.strftime("%Y-%m-%dT%H:%M:%SZ"), "direction": "asc", "page_size": 100, **({"page_token": token} if token else {})})
        page = broker._call("GET", f"/v2/account/activities/FILL?{q}", shape=(list, ()))
        out += [{k: x.get(k) for k in FILL} for x in page]
        if len(page) < 100:
            return out
        if page[-1]["id"] == token:
            raise RuntimeError("executions: no progress between pages")
        token = page[-1]["id"]
    raise RuntimeError("too many executions")


def config_of(repo: str, token: str, commits: list[str], get=run_journal._get) -> dict:
    """``trading/paper.json`` as it was in the version that traded. Two versions must agree on what is matched."""
    found = []
    for c in commits:
        blob = json.loads(get(f"{run_journal.API}/repos/{repo}/contents/trading/paper.json?ref={c}", token))
        found.append({k: json.loads(base64.b64decode(blob["content"]))[k] for k in ("symbol", "client_prefix", "start_date")})
    if not found or any(x != found[0] for x in found):
        raise Never(f"config: {len(found)} versions that do not agree")
    return found[0]


class Never(RuntimeError):
    """This day can never be matched, whatever is tried later: the reason is kept and it does not count."""


def one_day(broker: AlpacaPaper, repo: str, token: str, day: str, verdict: dict, get=run_journal._get) -> tuple[dict, dict]:
    """(result in full, the raw rows it was made from). Neither may be printed on GitHub."""
    from .session import collect, hours
    commits = verdict.get("traded") or verdict["commits"]
    if not commits:
        raise Never("no run touched this session")
    cfg = config_of(repo, token, commits, get)
    span = hours(broker, day)
    if span is None:
        raise RuntimeError("a kept session on a day without one")
    runs = collect(repo, token, day, span, get)
    lost = {r["id"] for r in verdict["runs"]} - {r["id"] for r in runs if not r["problem"]}
    if lost or not runs:                         # the verdict read them all: GitHub may answer in full again tomorrow, until it deletes them
        if verdict.get("eligible") is True and date.fromisoformat(day) > datetime.now(timezone.utc).date() - timedelta(days=80):
            raise RuntimeError(f"{len(lost)} logs are missing now")
        raise Never(f"{len(lost)} logs cannot be read any more")
    orders = [slim(o) for o in broker.orders(cfg["symbol"], f"{cfg['start_date']}T00:00:00Z")]
    fills = [f for f in activities(broker, day) if f["symbol"] == cfg["symbol"]]
    logs = [e for r in runs for e in r["events"] or []]
    r = match(day, cfg["client_prefix"], cfg["symbol"], orders, fills, logs)
    its = {f["order_id"] for f in fills}
    rows = [o for o in orders if o["id"] in its or any(x["id"] in its for x in o["legs"]) or str(o["created_at"])[:10] == day]
    return {**r, "config_commit": commits[0]}, {"orders": rows, "executions": fills, "logs": logs}


def main(argv=None) -> int:
    from .fills import read_only
    from .session import kept, keep
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="", help="one session; empty = every kept session that has no matching yet")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--details", action="store_true", help="the reasons in full; never on GitHub, whose logs are public")
    a = ap.parse_args(argv)
    if a.details and public.on_github():
        raise SystemExit("--details is refused here: this log is public")
    broker = AlpacaPaper(os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", ""), http=read_only(_http))
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    sessions, done, code = kept(repo, token, "sessions"), kept(repo, token, "matching"), 0
    for day in [a.day] if a.day else sorted(set(sessions) - set(done)):
        try:
            try:
                r, raw = one_day(broker, repo, token, day, sessions[day]["verdict"])
            except Never as e:
                r, raw = {"day": day, "matched": False, "reasons": [str(e)], "executions": 0, "positions": 0, "others": [], "states": {}}, None
            if a.details:
                print(json.dumps(r, indent=1))
            data = public.check("matching", {"result": public.result(r, raw)})
            done[day] = data
            print(json.dumps(data["result"], indent=1))
            code |= not r["matched"]
            if a.keep:
                said = keep(repo, token, day, data, "matching")
                print(said)
                code |= said not in ("kept", "already kept, not replaced")
        except Exception as e:                       # one day does not hold up the others; the text may hold account data
            print(f"{day}: not matched yet: {type(e).__name__}" + (f": {e}" if a.details else ""))
            code = 1
    c = counted({d: s["verdict"] for d, s in sessions.items()}, {d: m["result"] for d, m in done.items()})
    print(json.dumps(c, indent=1))
    return int(code)


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
