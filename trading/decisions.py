"""Were the bot's decisions of a session the ones its strategy makes on that day's bars?

A heartbeat proves a living process, bars that arrive prove a feed, and the matching proves that what was
decided was executed. None of them would notice an engine that decides wrongly. After the close the
strategy is therefore run again, by this code, on IEX's own history, and asked at every half-hour check
what the bot was asked: flat, or holding what it held. Each answer is compared with the bot's log:
  flat     a signal must be an entry order or a refusal for that check and side; no signal, nothing;
  holding  "leave" must be an exit for that reason; "stay" must be none.

History can differ a little from the bars that arrived live. So each check is asked again with its close
``TOLERANCE_BPS`` higher and lower: an answer that so small a change would turn is too close to call and
agrees with both. The bars go through the runner's own ``BarFilter`` first.

Two things may come between the bell and the bot, and neither is a wrong decision:
- the stop at the broker fills in the seconds before the bot acts (``ACTS_WITHIN``, by the broker's own time).
  Where the replay says "leave" the bot then has nothing left to sell. Nothing else is excused by it: an entry
  tried at that check, or one that a flat bot had to try, is judged as always;
- the feed corrects a minute after the bot has used it. The bot logs that (``bar_corrected``); a check decided
  before the correction, on a minute at or before it, that comes out differently now is ``undecided``: nobody can
  repeat it. The number is kept with the verdict. A few do not lose the day; more than ``MOST_UNDECIDED`` do.
A check that cannot be asked again is no agreement. Every check of the session is expected (``expected``), and one is
``not replayed``, never a difference and never silence, when
- the history lacks the minute that closed at its bell, or the session's first minute, which every check is measured from;
- the strategy could not have entered there at any price (``blind``): its warm-up or the close before that day is missing.
One such check is enough: the day has no whole evidence.
The result is sentences without a price, a side or a time but the close (``public.py``), and the number of the undecided.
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
ACTS_WITHIN = timedelta(seconds=15)   # from the bell to the bot's order: the bar comes after about 3 s, asked for every 4 s
MOST_UNDECIDED = 2
TRAIL = "noise trail"
ACTED = re.compile(r"-e-(\d{12})([LS])$")
SAID = re.compile(r"noise (up|down) k(\d+)")


def said(events: list[dict], day: str, local) -> tuple[dict[int, set[int]], list[tuple[datetime, datetime]], list[datetime], bool]:
    """({check: sides that the bot tried or refused}, [(start, end) of its positions], its exits on the
    strategy's word, is everything known) from the runner's own lines. ``local``: a log time -> New York."""
    tried, held, left, known, waiting = {}, set(), [], True, set()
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
                waiting.add(local(e["start"]))                     # a breach is logged while the position lives; its end comes later
            elif local(e["end"]).date() == bell.date():
                held.add((local(e["start"]), local(e["end"])))
        elif e.get("reason") == TRAIL and e.get("kind") != "entry":
            left.append(local(e["t"]))
    return tried, sorted(held), left, known and waiting <= {a for a, _ in held}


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


def expected(bell: datetime, close: datetime) -> list[int]:
    """The checks that the bot had to make in a session, by its hours alone and not by the bars that are there."""
    return [k for k in range(1, 24 * 60 // EVERY) if bell + timedelta(minutes=EVERY * k) < close - timedelta(minutes=5)]


def blind(strategy, bar: Bar) -> bool:
    """Flat, it would enter neither at half this close nor half above it: no price could have made it speak."""
    for x in (0.5, 1.5):
        c = bar.close * x
        if any(s.side for s in copy.deepcopy(strategy).on_bar(replace(bar, close=c, high=max(bar.high, c), low=min(bar.low, c)), None) or []):
            return False
    return True


def corrections(events: list[dict], day: str, local) -> list[tuple[datetime, datetime, datetime | None]]:
    """[(from, to, first minute)]: a check whose bell lay between ``from`` and ``to`` and whose bar is not older than
    ``first minute`` was decided on other bars than the final ones."""
    dawn, out, refused = datetime.fromisoformat(day), [], None
    rows = sorted((e for e in events if e.get("kind") in ("bar_corrected", "bar_correction_refused", "warm_up")), key=lambda e: local(e["t"]))
    for i, e in enumerate(rows):
        t = local(e["t"])
        denied = e["kind"] == "bar_corrected" and i + 1 < len(rows) and rows[i + 1]["kind"] == "bar_correction_refused"
        if e["kind"] == "bar_correction_refused":
            refused = refused or t                               # it went on with the old state
        elif not denied:
            if refused:
                out.append((refused, t, None))
                refused = None
            if e["kind"] == "bar_corrected":
                known = [datetime.fromisoformat(str(b)) for b in e.get("bars") or []]
                # Corrections are taken in before the new bar is judged: what is logged within the time to act was known.
                out.append((dawn, t - ACTS_WITHIN, min(known) if known and len(known) == e.get("count") else None))
    return out + ([(refused, datetime.max, None)] if refused else [])


def differences(day: str, strategy, bars: list[Bar], events: list[dict], local, close: datetime, filt=None) -> tuple[list[str], int]:
    """(what does not agree, [] when nothing; how many decisions are undecided). ``strategy``: a fresh one, as the
    bot makes it. ``bars``: its warm-up and that day, regular session. ``close``: the end of that session, New York.
    ``filt``: a fresh ``BarFilter`` of the bot."""
    tried, held, left, known = said(events, day, local)
    came = {b.ts for b in bars}                          # before the filter: what it drops here the bot's own dropped too
    if filt is not None:
        bars = [x for b in bars for x in filt.take(b, b.ts + timedelta(minutes=1))]
    today = [b for b in bars if b.ts.date().isoformat() == day]
    if not today:
        raise RuntimeError("no bars of that day to replay")
    if not known:
        return ["the decisions of the bot are not all readable"], 0
    other = [local(e["t"]) for e in events if e.get("kind") == "flatten" and e.get("reason") != TRAIL]
    fixed = corrections(events, day, local)
    n, undecided, seen, replayed = 0, 0, 0, set()
    bell = datetime.combine(today[0].ts.date(), time(9, 30))
    checks = expected(bell, close)
    whole = {k for k in checks if bell in came and bell + timedelta(minutes=EVERY * k - 1) in came}
    for b in bars:
        t = b.ts + timedelta(minutes=1)
        k = int((t - bell).total_seconds() // 60) // EVERY
        if b.ts.date() == bell.date() and k > seen and t < close - timedelta(minutes=5):
            seen = k
            if k not in whole or blind(strategy, b):
                strategy.on_bar(b, None)
                continue
            replayed.add(k)
            mine = tried.get(k, set())
            flat = lambda: mine <= answers(strategy, b, 0) - {0} if mine else 0 in answers(strategy, b, 0)  # noqa: E731, B023
            now = next(((a, z) for a, z in held if a <= t < z), None)
            if now is None:
                good = flat()
            else:
                side = next((s for i in range(k - 1, -1, -1) for s in tried.get(i, ()) if bell + timedelta(minutes=EVERY * i) <= now[0] + timedelta(minutes=1)), 0)
                gone = any(timedelta(0) <= x - t <= WAIT for x in left)
                want = answers(strategy, b, side) if side else set()
                stopped = not gone and now[1] - t <= ACTS_WITHIN and not any(t <= x <= t + WAIT for x in other)
                good = 1 in want and flat() if stopped and (mine or 1 in want) else int(gone) in want and not mine
            if not good:
                if any(a <= t <= z and (first is None or first <= b.ts) for a, z, first in fixed):
                    undecided += 1
                else:
                    n += 1
        strategy.on_bar(b, None)
    n += sum(1 for k in tried if k not in checks)                          # tried at a check that the session never had
    return ([f"{n} decisions differ from the replay"] if n else []) + ([f"decisions_not_replayed at {close.isoformat()}"] if set(checks) - replayed else []) + ([f"{undecided} decisions undecided"] if undecided > MOST_UNDECIDED else []), undecided
