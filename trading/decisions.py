"""Were the bot's decisions of a session the ones its strategy makes on that day's bars?

A heartbeat proves a living process, bars that arrive prove a feed, and the matching proves that what was
decided was executed. None of them would notice an engine that decides wrongly. After the close the
strategy is therefore run again, by this code, on IEX's own history, and asked at every half-hour check
what the bot was asked: flat, or holding what it held. Each answer is compared with the bot's log:
  flat     a signal must be an entry order or a refusal for that check and side; no signal, nothing;
  holding  "leave" must be an exit for that reason; "stay" must be none.

History can differ a little from the bars that arrived live. So each check is asked again with its close
``TOLERANCE_BPS`` higher and lower: an answer that so small a change would turn is too close to call and
agrees with both. The result is a list of sentences without a price, a side or a time (``public.py``).
"""

from __future__ import annotations

import copy
import re
from dataclasses import replace
from datetime import datetime, time, timedelta

from .models import Bar, Position

TOLERANCE_BPS = 2.0
EVERY = 30
WAIT = timedelta(minutes=10)          # an exit may need several tries
TRAIL = "noise trail"
ACTED = re.compile(r"-e-(\d{12})([LS])$")
SAID = re.compile(r"noise (up|down) k(\d+)")


def said(events: list[dict], day: str, local) -> tuple[dict[int, set[int]], list[tuple[datetime, datetime]], list[datetime], bool]:
    """({check: sides that the bot tried or refused}, [(start, end) of its positions], its exits on the
    strategy's word, is everything known) from the runner's own lines. ``local``: a log time -> New York."""
    tried, held, left, known = {}, set(), [], True
    bell = datetime.combine(datetime.fromisoformat(day).date(), time(9, 30))
    for e in events:
        m = ACTED.search(str(e.get("order", ""))) if e.get("kind") in ("entry_sending", "entry", "entry_error") else None
        if m:
            t = datetime.strptime(m[1], "%Y%m%d%H%M") + timedelta(minutes=1)
            if t.date() == bell.date():
                tried.setdefault(int((t - bell).total_seconds() // 60) // EVERY, set()).add(1 if m[2] == "L" else -1)
        elif e.get("kind") == "reject":
            m = SAID.search(str(e.get("signal", "")))
            if m:
                tried.setdefault(int(m[2]), set()).add(1 if m[1] == "up" else -1)
            else:
                known = False
        elif e.get("kind") == "exposure" and e.get("start"):
            if not e.get("end") or e.get("still_open"):
                known = False
            elif local(e["end"]).date() == bell.date():
                held.add((local(e["start"]), local(e["end"])))
        elif e.get("reason") == TRAIL and e.get("kind") != "entry":
            left.append(local(e["t"]))
    return tried, sorted(held), left, known


def answers(strategy, bar: Bar, side: int) -> set[int]:
    """What the strategy says at this bar when it holds ``side`` (0 = flat), at the close and just beside it:
    flat {-1, 0, 1}, holding {0 = stay, 1 = leave}."""
    out = set()
    for bps in (0.0, TOLERANCE_BPS, -TOLERANCE_BPS):
        c = bar.close * (1 + bps / 1e4)
        b = replace(bar, close=c, high=max(bar.high, c), low=min(bar.low, c))
        p = Position(bar.symbol, side, bar.open, bar.open, None, bar.ts, 0.0, "") if side else None
        signals = copy.deepcopy(strategy).on_bar(b, p) or []
        out.add(int(any(s.side == 0 for s in signals)) if side else next((s.side for s in signals if s.side), 0))
    return out


def differences(day: str, strategy, bars: list[Bar], events: list[dict], local, close: datetime) -> list[str]:
    """[] when every decision agrees. ``strategy``: a fresh one, as the bot makes it. ``bars``: its warm-up and
    that day, regular session. ``close``: the end of that session, New York."""
    tried, held, left, known = said(events, day, local)
    today = [b for b in bars if b.ts.date().isoformat() == day]
    if not today:
        raise RuntimeError("no bars of that day to replay")
    if not known:
        return ["the decisions of the bot are not all readable"]
    n, seen = 0, 0
    bell = datetime.combine(today[0].ts.date(), time(9, 30))
    for b in bars:
        t = b.ts + timedelta(minutes=1)
        k = int((t - bell).total_seconds() // 60) // EVERY
        if b.ts.date() == bell.date() and k > seen and t < close - timedelta(minutes=5):
            seen = k
            now = next(((a, z) for a, z in held if a <= t < z), None)
            if now is None:
                want = answers(strategy, b, 0)
                n += not (tried.get(k, set()) <= want - {0} if tried.get(k) else 0 in want)
            else:
                side = next((s for i in range(k, -1, -1) for s in tried.get(i, ()) if bell + timedelta(minutes=EVERY * i) <= now[0] + timedelta(minutes=1)), 0)
                gone = any(timedelta(0) <= x - t <= WAIT for x in left)
                n += side == 0 or int(gone) not in answers(strategy, b, side)
        strategy.on_bar(b, None)
    n += sum(1 for k in tried if k > seen or k < 1)                        # tried at a check that the replay never had
    return [f"{n} decisions differ from the replay"] if n else []
