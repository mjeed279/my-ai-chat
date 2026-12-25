"""How long was a position without protection? From the broker's own timestamps, nothing else.

For each position of the bot, from its FIRST partial fill until it is flat:
- ``no_stop_s``: longest stretch in which no working stop covered the whole position. This is the
  number the acceptance criterion uses (at most 5 seconds, room thread plan-16, round 16).
- ``entry_no_stop_s``, ``exit_no_stop_s``, ``other_no_stop_s``: the longest such stretch from the first fill on, up to
  the last one, and in between. One that lasts from the first to the last fill counts as the entry's.
- ``bare_s``: longest stretch with neither such a stop nor a working exit for the whole position
  (a bracket's far target is not an exit).
- ``working_s``, ``triggered_s``, ``unknown_s``, ``without_s``: how the whole time divides. ``triggered``: the stop
  has been touched, or was moved through the price as our exit, and waits for its fill: it is on its way
  but no longer a limit to the loss. ``unknown``: a stop is being placed, moved or cancelled and the
  broker does not say whether it works. They describe; ``no_stop_s`` stays the criterion.
- ``outside_session_s``: regular stops do not trigger outside the session (09:30-16:00 New York, 13:00 on half days),
  whatever their status.
- ``surplus_s``: longest stretch in which our stops could have sold more than was held. ``stray_s``: seconds in which
  one of them still worked after the position was gone. Both could turn the position round; more than the limit is a breach.

A leg of a bracket or OTO works only from the moment its parent is completely filled. An order
whose times cannot be read makes the result ``unknown``: that is not protection.
"""

from __future__ import annotations

import math
from datetime import datetime, time

from .alpaca_data import NY
from .hours import close_time

LIMIT_S = 5.0
END = ("canceled_at", "expired_at", "failed_at", "replaced_at")
OPEN = ("new", "accepted", "held", "partially_filled", "pending_replace")
EPS = 1e-6


class Unknown(ValueError):
    pass


def ts(s) -> datetime:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError as e:
        raise Unknown(f"unreadable time {s!r}") from e


def num(x) -> float:
    """A number of the broker's record. A missing one is unknown, never zero."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = math.nan
    if not math.isfinite(v):
        raise Unknown(f"unreadable number {x!r}")
    return v


def fills_of(x: dict, filled: float, executions: dict | None) -> list[tuple]:
    """[(time, shares)]. An order's own record has one time, the last one: an entry that filled in
    parts was bare from its first part on, so only single executions tell the truth."""
    if filled <= EPS:
        return []
    if executions is None:
        raise Unknown("no single executions: the time of the first fill cannot be known")
    got = [(t, abs(q)) for t, q, *_ in executions.get(x["id"], [])]
    if abs(sum(q for _, q in got) - filled) > EPS:
        raise Unknown(f"order {x['id']}: executions do not add up to {filled:g}")
    return sorted(got)


def strays(orders: list[dict], executions: dict | None) -> list[str]:
    known = {x["id"] for o in orders for x in (o, *(o.get("legs") or []))}
    return sorted(set(executions or {}) - known)


def ours(orders: list[dict], prefix: str, executions: dict | None = None) -> list[dict]:
    """The bot's orders and their legs once each, with ``live`` and ``end`` (None = still working)."""
    out, seen = [], set()
    for o in orders:
        if not str(o.get("client_order_id", "")).startswith(prefix + "-"):
            continue
        for leg in (None, *(o.get("legs") or [])):
            x = o if leg is None else leg
            if x["id"] in seen:
                continue
            seen.add(x["id"])
            live, filled = ts(x["submitted_at"]), num(x.get("filled_qty"))
            if x.get("type") == "stop" and x.get("created_at"):   # Alpaca moves submitted_at to the moment a stop is touched
                live = min(live, ts(x["created_at"]))
            if leg is not None:                               # inactive until the parent is complete
                live = max(live, ts(o["filled_at"])) if o.get("filled_at") else None
            if filled > EPS and filled >= num(x.get("qty")) - EPS:
                end = ts(x["filled_at"])
            elif x.get("status") == "pending_new":               # not working yet
                live = end = None
            elif x.get("status") == "pending_cancel":            # nobody can tell whether it still works
                end = ts(x.get("updated_at"))
            elif x.get("status") in OPEN:
                end = None
            else:
                end = next((ts(x[k]) for k in END if x.get(k)), None) or ts(x.get("updated_at"))
            # Touched: Alpaca writes the moment into ``submitted_at`` of a resting stop. A leg gets one when it is
            # activated too, milliseconds after its parent's fill: that is no touch. One that we moved is sent
            # through the price, so it counts as touched from its first moment.
            moved = x.get("type") == "stop" and str(x.get("client_order_id", "")).startswith(prefix + "-x-")
            touched = None
            if x.get("type") == "stop" and live:
                sent = ts(x["submitted_at"])
                marks = [t for t, _ in fills_of(x, filled, executions)] + ([sent] if (sent - live).total_seconds() > 2 else [])
                touched = live if moved else min(marks, default=None)
            doubt = x.get("type") == "stop" and x.get("status") in ("pending_new", "pending_cancel", "pending_replace")
            is_exit = x.get("type") == "market" or str(x.get("client_order_id", "")).startswith(prefix + "-x-")
            out.append({"id": x["id"], "entry": leg is None and str(x["client_order_id"]).startswith(prefix + "-e-"), "exit": is_exit, "type": x.get("type"), "side": 1 if x.get("side") == "buy" else -1, "qty": num(x.get("qty")),
                        "filled": filled, "fills": fills_of(x, filled, executions),
                        "live": live, "end": end, "touched": touched, "doubt": ts(x.get("updated_at") or x["submitted_at"]) if doubt else None})
    return out


def positions(orders: list[dict], prefix: str, now: datetime, cuts=(), executions: dict | None = None) -> list[dict]:
    """One row per position, from its first executed share. ``executions``: {order id: [(time, qty, ...)]}.
    ``orders`` must be everybody's: an execution whose order is not among them may have been ours."""
    lost = strays(orders, executions)
    if lost:
        raise Unknown(f"executions without their order: {', '.join(lost)[:120]}")
    rows = ours(orders, prefix, executions)
    other = {"entry": False}                               # ``cuts``: (time, signed qty) of our shares that others closed
    fills = sorted([*((t, x["side"] * n, x) for x in rows for t, n in x["fills"]), *((t, q, other) for t, q in cuts)], key=lambda f: (f[0], not f[2]["entry"]))      # at one instant what opens comes before what closes
    out, qty, start, inside, meant = [], 0.0, None, [], True
    for t, q, x in fills:
        if qty == 0:
            start, inside, meant = t, [], x["entry"]
        inside.append((t, q))
        qty = 0.0 if abs(qty + q) < EPS else qty + q
        if qty == 0:
            out.append(measure(rows, inside, start, t, meant))
    if qty:
        out.append({**measure(rows, inside, start, now, meant), "still_open": True})
    for x, gap in zip(out, [*zip(out, out[1:]), *([(out[-1], None)] if out else [])]):
        x["stray_s"] = round(stray(rows, ts(x["end"]), ts(gap[1]["start"]) if gap[1] else now), 3) if not x.get("still_open") else 0.0
    return out


def stray(rows: list[dict], a: datetime, b: datetime) -> float:
    """Seconds between ``a`` and ``b``, when nothing was held, in which a stop of ours could have opened a
    position. An entry's own sleeping stop does not count: it is not ``live``."""
    spans = sorted((max(a, x["live"]), min(b, x["end"] or b)) for x in rows if x["type"] == "stop" and x["live"])
    total, reached = 0.0, a
    for lo, hi in spans:
        if hi > max(lo, reached):
            total += (hi - max(lo, reached)).total_seconds()
            reached = hi
    return total


def left(x: dict, at: datetime) -> float:
    """What the order could still sell at ``at``: its size less its own executions until then. The size
    is the last one the broker shows; if it was larger before, that is not known and not assumed."""
    return x["qty"] - sum(n for t, n in x["fills"] if t <= at)


def measure(rows: list[dict], fills: list, start: datetime, end: datetime, meant: bool) -> dict:
    """``flipped``: the position changed sides, or was opened by something other than an entry.
    ``surplus_s``: longest stretch in which our working stops could have sold more than was held: such a stop
    covers the position and would turn it round. ``bare_now_s``: the stretch without a stop that still lasts."""
    cuts = {start, end, *(t for t, _ in fills)}
    for x in rows:
        for t in (x["live"], x["end"], x["touched"], x["doubt"]):
            if t and start < t < end:
                cuts.add(t)
    cuts, best, run, overnight, side0 = sorted(cuts), {"no_stop": 0.0, "bare": 0.0}, {"no_stop": 0.0, "bare": 0.0}, 0.0, None
    much = most = 0.0
    split = dict.fromkeys(("working", "triggered", "unknown", "without"), 0.0)
    flipped, runs, since = not meant, {"entry": 0.0, "exit": 0.0, "other": 0.0}, None
    held = lambda at: sum(n for t, n in fills if t <= at)  # noqa: E731
    working = lambda at, q: [x for x in rows if x["side"] * q < 0 and x["live"] and x["live"] <= at and (x["end"] is None or x["end"] > at)]  # noqa: E731
    covered = lambda at: sum(left(x, at) for x in working(at, held(at)) if x["type"] == "stop") >= abs(held(at)) - EPS  # noqa: E731
    for a, b in zip(cuts, cuts[1:]):
        q = held(a)
        side0 = side0 or (1 if q > 0 else -1)
        flipped |= q * side0 < 0
        work = working(a, q)
        stop = covered(a)
        out = sum(left(x, a) for x in work if x["exit"]) >= abs(q) - EPS
        sec = (b - a).total_seconds()
        calm = sum(left(x, a) for x in work if x["type"] == "stop" and not (x["touched"] and x["touched"] <= a) and not (x["doubt"] and x["doubt"] <= a)) >= abs(q) - EPS
        much = much + sec if sum(left(x, a) for x in work if x["type"] == "stop") > abs(q) + EPS else 0.0
        most = max(most, much)
        doubt = any(x["doubt"] and x["doubt"] <= a for x in rows)
        split["working" if calm else "unknown" if doubt else "triggered" if stop else "without"] += sec
        since = None if stop else since or a
        if since and (b == end or covered(b)):                # this stretch is over
            part = "entry" if since == start else "exit" if b == end else "other"
            runs[part] = max(runs[part], (b - since).total_seconds())
        for k, safe in (("no_stop", stop), ("bare", stop or out)):
            run[k] = 0.0 if safe else run[k] + sec
            best[k] = max(best[k], run[k])
        t0, t1 = a.astimezone(NY), b.astimezone(NY)
        if t0.date() != t1.date() or t1.replace(tzinfo=None).time() > close_time(t1.date()) or t0.time() < time(9, 30):
            overnight += sec
    return {"start": start.isoformat(), "end": end.isoformat(), "seconds": (end - start).total_seconds(), "over": best["no_stop"] > LIMIT_S or most > LIMIT_S, "surplus_s": round(most, 3), "bare_now_s": round(run["no_stop"], 3), "no_stop_s": round(best["no_stop"], 3), "bare_s": round(best["bare"], 3),
            "outside_session_s": round(overnight, 3), "flipped": flipped, **{f"{k}_no_stop_s": round(v, 3) for k, v in runs.items()}, **{f"{k}_s": round(v, 3) for k, v in split.items()}}


def report(orders: list[dict], prefix: str, now: datetime, cuts=(), executions: dict | None = None) -> dict:
    try:
        p = positions(orders, prefix, now, cuts, executions)
    except (Unknown, KeyError, TypeError) as e:
        return {"status": "unknown", "error": f"{type(e).__name__}: {e}"[:200], "positions": []}
    worst = max((x["no_stop_s"] for x in p), default=0.0)
    bad = [x["start"] for x in p if x["over"] or x["stray_s"] > LIMIT_S or x["outside_session_s"] > 0 or x["flipped"]]
    return {"status": "breach" if bad else "ok", "limit_s": LIMIT_S, "worst_no_stop_s": worst, "breaches": bad, "positions": p}
