"""Does what our logs say agree with what the broker executed, trade by trade?

Equal counts prove nothing. For one kept session (``session.py``) this reads the broker's orders and
every single execution of that day and checks:
  executions  each has its own id, once; its order is known; symbol, side, quantity and price agree
              with that order; its time is inside the life of the order; the running total adds up;
  orders      the executions add up to the filled quantity and the average price; a cancelled order
              keeps only what it filled, a rejected one nothing;
  logs        every order that we logged as confirmed exists, and every order with our prefix is
              named in our logs; quantity, side and price of each logged entry are the broker's;
  positions   built again from the raw rows by ``recount``, which shares no code with exposure.py or the
              runner's book: each starts and ends exactly where one exposure record says, that record's
              seconds without a stop come out the same, all are closed, no stop worked for more shares
              than were held, and nobody else closed any of them.
Other clients' orders in the account are listed apart. If one of them closed shares of ours, the
session fails.

The kept session is never changed. The result is a second file, ``matching/<day>.json``. That branch and
the job's log are public, so only codes, counts and a keyed fingerprint of the raw rows leave the job
(``public.py``); ``--details`` prints the reasons in full on the owner's own machine and is refused on
GitHub. The logs come from the runs themselves, the symbol and the prefix from the configuration of the
commit that traded, not from today's. A day that does not match is a red job. ``counted`` is the only place that joins the two: a session counts
when its verdict is eligible AND its matching passed AND no late evidence stands against either. No
matching yet means it does not count. The broker can correct its records afterwards: for a week a
matched day is read again, and when other records no longer match, ``late-matching/<day>.json`` says so.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import urllib.parse
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby

from . import public, run_journal
from .hours import close_time
from .paper import EPS, NY, AlpacaPaper, _http

ORDER = ("id", "client_order_id", "created_at", "submitted_at", "filled_at", "canceled_at", "expired_at", "failed_at", "replaced_at", "replaced_by", "replaces", "updated_at",
         "symbol", "side", "type", "order_class", "qty", "filled_qty", "filled_avg_price", "limit_price", "stop_price", "status")
FILL = ("id", "order_id", "symbol", "side", "qty", "price", "transaction_time", "type", "cum_qty", "leaves_qty", "order_status")
SLACK = timedelta(seconds=1)            # the broker rewrites submitted_at a moment after created_at
DEAD = ("rejected", "suspended")
ENDS = ("canceled_at", "expired_at", "failed_at", "replaced_at")
WORKS = ("new", "accepted", "held", "partially_filled", "pending_replace", "filled")          # a filled one ends when nothing is left of it
BARE_S = 5.0                            # the acceptance criterion, written down a second time on purpose
AGREE_S = 0.002                         # two sums of the same times, each rounded to a millisecond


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


def recount(orders: list[dict], prefix: str, fills: list[dict], now: datetime) -> dict:
    """Our positions once more, by other means than exposure.py: everything that happened goes through one
    queue in time order, and the state between two moments is what counts. ``fills``: raw executions of all
    clients. A leg works from the execution that completes its parent, not from the order's own time stamp.
    ``surplus_s``: longest time that our stops could sell more than was held. ``stray_s``: time that one of them
    still worked after the position was gone. ``loose_s``: the worst of both, stops on the wrong side included."""
    size = {x["id"]: num(x["qty"]) for o in orders for x in (o, *(o.get("legs") or [])) if x.get("qty") is not None}
    queue, left, sign, ours, entries, whole = [], {}, {}, set(), set(), {}
    done: dict[str, float] = {}
    for f in sorted(fills, key=lambda f: ts(f["transaction_time"])):
        i, t = f["order_id"], ts(f["transaction_time"])
        done[i] = done.get(i, 0.0) + num(f["qty"])
        if i in size and done[i] >= size[i] - EPS:
            whole.setdefault(i, t)
        queue.append((t, "fill", i, way(f["side"]) * num(f["qty"])))
    for o in orders:
        if not str(o.get("client_order_id", "")).startswith(prefix + "-"):
            continue
        if str(o["client_order_id"]).startswith(prefix + "-e-"):
            entries.add(o["id"])
        for x in (o, *(o.get("legs") or [])):
            if x["id"] in ours:
                continue
            ours.add(x["id"])
            if x.get("type") != "stop" or x.get("status") == "pending_new":
                continue
            begin = min(ts(x[k]) for k in ("created_at", "submitted_at") if x.get(k))
            if x is not o:
                if o["id"] not in whole:
                    continue                                     # asleep until its parent is complete
                begin = max(begin, whole[o["id"]])
            end = None if x["status"] in WORKS else min((ts(x[k]) for k in ENDS if x.get(k)), default=None) or ts(x["updated_at"])
            if end is None or end > begin:
                left[x["id"]], sign[x["id"]] = num(x["qty"]), way(x["side"])
                queue.append((begin, "on", x["id"], 0.0))
                if end:
                    queue.append((end, "off", x["id"], 0.0))
    held = theirs = taken = bare = loose = loosest = much = 0.0
    working, out, cur, before = set(), [], None, None

    def leave(t, still=False):
        nonlocal cur, bare, much
        a, b = cur["start"].astimezone(NY), t.astimezone(NY)
        cur.update(end=t, open=still, outside=a.date() != b.date() or a.time() < time(9, 30) or b.time() > close_time(b.date()), no_stop_s=round(cur["no_stop_s"], 3), surplus_s=round(cur["surplus_s"], 3), stray_s=0.0)
        out.append(cur)
        cur, bare, much = None, 0.0, 0.0
    for t, batch in groupby([*sorted(queue, key=lambda e: e[0]), (now, "now", None, 0.0)], key=lambda e: e[0]):
        if before is not None:                                   # nothing changed between the last moment and this one
            guard = {s: sum(left[i] for i in working if sign[i] == s) for s in (1, -1)}
            against = guard[-1 if held > 0 else 1] if held else 0.0
            spare = max(guard.values()) if not held else max(against - abs(held), guard[1 if held > 0 else -1])
            loose = loose + (t - before).total_seconds() if spare > EPS else 0.0
            loosest = max(loosest, loose)
            if not cur and out and guard != {1: 0, -1: 0}:
                out[-1]["stray_s"] += (t - before).total_seconds()
            if cur:
                much = much + (t - before).total_seconds() if against > abs(held) + EPS else 0.0
                cur["surplus_s"] = max(cur["surplus_s"], much)
                bare = 0.0 if against >= abs(held) - EPS else bare + (t - before).total_seconds()
                cur["no_stop_s"] = max(cur["no_stop_s"], bare)
        for _, what, i, q in batch:
            if what == "on":
                working.add(i)
            elif what == "off":
                working.discard(i)
            elif what == "fill":
                if i in ours:
                    if i in left:
                        left[i] -= abs(q)
                else:                                            # two owners: what they sell beyond their own is ours
                    theirs, against_us = theirs + q, q * held < 0
                    short = -theirs * (1 if held > 0 else -1) if against_us else 0.0
                    if short <= EPS:
                        continue
                    q = (-1 if held > 0 else 1) * min(short, abs(held))
                    theirs, taken = theirs - q, taken + abs(q)
                if cur is None:
                    cur = {"start": t, "no_stop_s": 0.0, "surplus_s": 0.0, "flipped": i not in entries, "side": 1 if q > 0 else -1}
                held = held + q if abs(held + q) >= EPS else 0.0
                if not held:
                    leave(t)
                elif held * cur["side"] < 0:
                    cur["flipped"] = True
        before = t
    if cur:
        leave(now, True)
    for x in out:
        x["bad"] = max(x["no_stop_s"], x["surplus_s"], x["stray_s"]) > BARE_S or x["outside"] or x["flipped"]
        x["stray_s"] = round(x["stray_s"], 3)
        loosest = max(loosest, x["surplus_s"], x["stray_s"])
    return {"positions": out, "taken": taken, "loose_s": round(loosest, 3), "held": held}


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
    again, start = None, datetime.fromisoformat(day).replace(tzinfo=NY)
    alive = [o for o in orders if any(x["id"] in by or x.get("status") in WORKS[:-1] or on(x) or any(x.get(k) and ts(x[k]) >= start for k in ENDS) for x in (o, *(o.get("legs") or [])))]
    try:
        last = max((ts(x[k]) for o in alive for x in (o, *(o.get("legs") or [])) for k in ENDS if x.get(k)), default=start)
        again = recount(alive, prefix, [f for fs in by.values() for f in fs], max([last, *(ts(f["transaction_time"]) for fs in by.values() for f in fs)]) + timedelta(seconds=1))
    except (KeyError, TypeError, ValueError) as e:
        why.append(f"exposure cannot be computed again: {type(e).__name__}: {e}")
    found = {(x["start"], x["end"]): x for x in again["positions"]} if again else {}
    if again and again["held"]:
        why.append(f"{again['held']:g} shares of ours are still open")
    if again and again["taken"] > EPS:
        why.append("another client closed shares of ours")
    elif again and any(e.get("kind") == "closed_by_others" for e in events):
        why.append("another client closed shares of ours, says the log, and the executions do not show it")
    if again and again["loose_s"] > BARE_S:
        why.append(f"the broker's records give {again['loose_s']} s with a stop for more shares than were held")
    said: dict[tuple, set] = {}
    for e in events:
        if e.get("kind") == "exposure" and e.get("start") and e.get("end") and ts(e["end"]).astimezone(NY).date().isoformat() == day:
            said.setdefault((ts(e["start"]), ts(e["end"])), set()).add((e.get("status"), e.get("no_stop_s")))
    for a, b in sorted({k for k, x in found.items() if not x["open"]} - set(said)):
        why.append(f"position {a.isoformat()} to {b.isoformat()}: no exposure record of it")
    for a, b in sorted(set(said) - set(found)):
        why.append(f"exposure record {a.isoformat()} to {b.isoformat()}: the broker shows no such position")
    for k, x in found.items():
        name, ok = f"position {x['start'].isoformat()}", "breach" if x["bad"] else "ok"
        if any(s != ok or type(n) not in (int, float) or not abs(n - x["no_stop_s"]) <= AGREE_S for s, n in said.get(k, ())):
            why.append(f"{name}: the log says {sorted(said[k], key=str)}, the broker's records give {ok} {x['no_stop_s']} s")
        if x["no_stop_s"] > BARE_S or x["outside"] or x["flipped"]:
            why.append(f"{name}: {x['no_stop_s']} s without a stop")
    others = sorted({str(flat[i].get("client_order_id")) for i in by if i not in ours})
    return {"day": day, "matched": not why, "reasons": why, "executions": len(seen), "positions": sum(not x["open"] for x in found.values()), "others": others,
            "states": {s: sum(1 for i in ours if flat[i]["status"] == s and on(flat[i])) for s in sorted({flat[i]["status"] for i in ours if on(flat[i])})}}


def counted(sessions: dict[str, dict], matchings: dict[str, dict], late=()) -> dict:
    """{day: verdict or matching result} -> the days that count, and why each other one does not.
    ``late``: the days with evidence against them that came after their verdict."""
    out, no = [], {}
    for d in sorted(sessions):
        v, m = sessions[d], matchings.get(d)
        if v.get("day") != d or (m is not None and m.get("day") != d):
            no[d] = "a file about another day"
        elif v.get("eligible") is not True:
            no[d] = "not eligible"
        elif d in late:
            no[d] = "late evidence against it"
        elif m is None:
            no[d] = "not matched with the broker yet"
        elif m.get("matched") is not True:
            no[d] = "the matching failed: " + "; ".join(m.get("reasons", []))[:200]
        else:
            out.append(d)
    return {"counted": out, "not_counted": no}


def shown(c: dict, sessions: dict[str, dict]) -> dict:
    """``counted`` as it is printed: a day on which nothing ran was not measured, and that is no failed test.
    Words only. ``counted`` decides. No ``runs`` in the file, or null, does not say that nothing ran."""
    def why(d: str, said: str) -> str:
        v = sessions[d]
        if said != "not eligible" or v.get("no_session"):
            return said
        if v.get("runs") == []:
            return "not measured: no runs"
        return "; ".join([said, *v.get("reasons", [])[:1]])
    return {**c, "not_counted": {d: why(d, said) for d, said in c["not_counted"].items()}}


def activities(broker: AlpacaPaper, day: str) -> list[dict]:
    """Every raw execution of the account on that New York day."""
    d = date.fromisoformat(day)
    a, b = (datetime(x.year, x.month, x.day, tzinfo=NY).astimezone(timezone.utc) for x in (d, d + timedelta(days=1)))
    out, token, seen = [], None, set()
    for _ in range(200):
        q = urllib.parse.urlencode({"after": a.strftime("%Y-%m-%dT%H:%M:%SZ"), "until": b.strftime("%Y-%m-%dT%H:%M:%SZ"), "direction": "asc", "page_size": 100, **({"page_token": token} if token else {})})
        page = broker._call("GET", f"/v2/account/activities/FILL?{q}", shape=(list, ()))
        out += [{k: x.get(k) for k in FILL} for x in page]
        if len(page) < 100:
            return out
        token = page[-1]["id"]
        if token in seen:
            raise RuntimeError("executions: no progress between pages")
        seen.add(token)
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
    from .session import LATE, kept, keep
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
    late, late_matching = kept(repo, token, "late"), kept(repo, token, "late-matching")
    verdicts, results = {d: s.get("verdict") or {} for d, s in sessions.items()}, {d: m.get("result") or {} for d, m in done.items()}
    recent = (datetime.now(timezone.utc) - LATE).date().isoformat()
    again = [d for d in counted(verdicts, results, {*late, *late_matching})["counted"] if d >= recent] if a.keep and not a.day else []
    for day in [a.day] if a.day else [*sorted(set(sessions) - set(done)), *again]:
        try:
            try:
                r, raw = one_day(broker, repo, token, day, verdicts[day])
            except Never as e:
                r, raw = {"day": day, "matched": False, "reasons": [str(e)], "executions": 0, "positions": 0, "others": [], "states": {}}, None
            if a.details:
                print(json.dumps(r, indent=1))
            data = public.check("matching", {"result": public.result(r, raw)})
            folder = "late-matching" if day in again else "matching"
            if day in again:                         # the logs may be gone by now: only other records of the broker are news
                if r["matched"] or raw is None or public.fits(results[day].get("raw_hmac"), raw):
                    continue
                late_matching[day] = data
                print(f"{day}: it matched, and the broker's records of today do not")
            else:
                results[day] = data["result"]
            print(json.dumps(data["result"], indent=1))
            code |= not r["matched"]
            if a.keep:
                said = keep(repo, token, day, data, folder)
                print(said)
                code |= said not in ("kept", "already kept, not replaced")
        except Exception as e:                       # one day does not hold up the others; the text may hold account data
            print(f"{day}: not matched yet: {type(e).__name__}" + (f": {e}" if a.details else ""))
            code = 1
    c = counted(verdicts, results, {*late, *late_matching})
    print(json.dumps(shown(c, verdicts), indent=1))
    return int(code)


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
