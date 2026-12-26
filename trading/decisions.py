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
- the history of the sessions before lacks a minute that the noise area is measured from (``warm``): the strategy would
  take the next bar in its place without a word, and another width of the area is another decision;
- one of those minutes is there, but the bot's filter does not hand it on, or would perhaps have judged it otherwise with
  a minute that is missing before it (``certain``): what the bot decided by is then not known;
- the strategy lacked what it decides by (``ready``): the session's open, the close before it, enough warm-up, and
  for an entry a volume;
- it held a position, a minute since the open is missing or perhaps judged otherwise (or one of the last minutes of the
  session before, by which the filter cuts the first wicks: ``unmeasured``), and the answer hangs on the session's VWAP (``by_area``): one
  minute with a large volume can turn it, so no number of missing minutes is small enough. An entry asks only whether
  there was a volume at all, and an exit that the noise area alone demands comes at any VWAP: both are judged as always.
A minute is no gap when the caller has evidence that nothing traded in it (``silent``). That its bar is missing is none.
The minutes that a check is measured from are needed even so: the evidence does not say what the bot used in their place.
One such check is enough: the day has no whole evidence.
The result is sentences without a price, a side or a time but the close (``public.py``), and the number of the undecided.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta

from .data import trading_days
from .hours import close_time
from .models import Bar, Position

TOLERANCE_BPS = 2.0
EVERY = 30
WAIT = timedelta(minutes=10)          # an exit may need several tries
ACTS_WITHIN = timedelta(seconds=15)   # from the bell to the bot's order: the bar comes after about 3 s, asked for every 4 s
MOST_UNDECIDED = 2
EDGE = 1e-12                          # relative: nearer to a limit of the filter than this, rounding decides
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


def warm(strategy, day: date, checks: list[int], there: set[datetime]) -> set[int]:
    """The checks whose noise area is measured from the minutes it is defined by, in each of the ``lookback`` sessions
    before ``day``: the open, the minute at that check's bell, and of the last session the close. ``there``: the minutes
    whose bar reached the strategy for certain. The calendar names the sessions, so one without any bar is missed too;
    a day with bars that it does not know is one the strategy has measured all the same."""
    seen = {t.date() for t in there if t.date() < day}
    before = sorted(seen | set(trading_days(day - timedelta(days=2 * strategy.lookback + 14), day - timedelta(days=1))))[-strategy.lookback:]
    at = lambda d, m: datetime.combine(d, time(9, 30)) + timedelta(minutes=m)  # noqa: E731
    ends = {d: datetime.combine(d, close_time(d)) for d in before}
    if any(at(d, 0) not in there for d in before) or ends[before[-1]] - timedelta(minutes=1) not in there:
        return set()
    return {k for k in checks if all(at(d, EVERY * k - 1) in there for d in before if at(d, EVERY * k) <= ends[d])}   # a half day has no later check


def branches(b: Bar, state: tuple, filt) -> list[tuple]:
    """What ``BarFilter.take`` may do with ``b`` when its last close lies anywhere from ``lo`` to ``hi``: every
    [(state after it, minutes handed on, minutes dropped)]. A state is (lo, hi, day of the last close or None for an earlier
    one, bar that waits or None). The limits are ``BarFilter``'s own, solved for the last close; ``EDGE`` keeps both
    answers where rounding decides."""
    lo, hi, day, held = state
    today = b.ts.date()
    now = (b.close, b.close, today, None)                        # the state after any bar that is handed on

    def cut(x, y):
        x, y = max(lo, x * (1 - EDGE)), min(hi, y * (1 + EDGE))
        return [(x, y)] if x <= y else []

    lost, out = (), []
    if held is not None:
        if abs(b.close / held.close - 1) <= filt.confirm:
            return [(now, (held.ts, b.ts), ())]
        m = filt.max_minute_move if held.ts.date() == day else filt.max_overnight_move
        low, top = b.close / (1 + m), b.close / (1 - m)
        up = lo < held.close                                     # it waits because it lies far above the last close, or far below
        if cut(0.0, low) if up else cut(top, math.inf):
            out.append((now, (held.ts, b.ts), ()))               # further the same way
        rest = cut(low, math.inf) if up else cut(0.0, top)
        if not rest:
            return out
        (lo, hi), lost = rest[0], (held.ts,)
    m = filt.max_minute_move if today == day else filt.max_overnight_move
    low, top = b.close / (1 + m), b.close / (1 - m)              # a last close below or above these: the bar waits
    high, deep = b.high / (1 + m), b.low / (1 - m)               # below or above these: its wick is too long
    if cut(high, deep):
        out.append((now, (b.ts,), lost))
    for there, x, y in ((b.high > b.close, low, min(high, top)), (b.low < b.close, max(deep, low), top)):
        out += [((*r, day, None), (), (*lost, b.ts)) for r in cut(x, y) if there]
    return out + [((*r, day, b), (), lost) for r in cut(0.0, low) + cut(top, math.inf)]


def certain(bars: list[Bar], filt, silent=frozenset()) -> tuple[list[Bar], set[datetime], set[datetime]]:
    """(what the filter hands on; the minutes that it hands on whatever the missing minutes were; those and the ones that
    it drops whatever they were).

    The filter judges a bar by the last one it believed. After a gap nobody knows which that was, so every last close is
    followed (``branches``) until all of them have led to the same one. Two closes near each other do not prove that: the
    first bar's wick may have been too long for the last close, and then the second is judged by that one too.
    This is about which bars come, not about how their wicks are cut (``unmeasured``). Without a filter every bar comes."""
    if filt is None:
        return bars, {b.ts for b in bars}, {b.ts for b in bars}
    out, states, passed, dropped, before = [], set(), set(), set(), None
    for b in bars:
        now, waits, today = b.ts + timedelta(minutes=1), filt.held, b.ts.date()
        possible = filt.why_impossible(b, now) is None           # what is impossible is dropped from any state
        out += filt.take(b, now)
        missing = []
        if before is not None:
            d = before.ts.date()
            for x in [d] if d == today else sorted({d, today, *trading_days(d, today)}):
                first = before.ts + timedelta(minutes=1) if x == d else datetime.combine(x, time(9, 30))
                last = b.ts if x == today else datetime.combine(x, close_time(x))
                missing += [t for t in (first + timedelta(minutes=i) for i in range(int((last - first).total_seconds() // 60))) if t not in silent]
        if missing:
            open_ = {h.ts for h in (waits, *(s[3] for s in states)) if h is not None}
            passed |= open_                                      # the missing minute was to confirm them, or not
            dropped |= open_
            states = {(0.0, math.inf, x, None) for x in {None, *(t.date() for t in missing if t.date() == today)}}
        if states and possible:
            after = [x for s in states for x in branches(b, s, filt)]
            states = {s for s, _, _ in after}
            if missing:                                          # a bar that waited in the gap may have been confirmed by this one
                states.add((b.close, b.close, today, None))
                passed.add(b.ts)
            for _, yes, no in after:
                passed.update(yes)
                dropped.update(no)
            if states == {(b.close, b.close, today, None)}:
                states = set()                                   # one state is left: the filter's own
        before = b
    open_ = {h.ts for h in (filt.held, *(s[3] for s in states)) if h is not None}       # still waiting at the end
    came = {b.ts for b in bars}
    return out, {b.ts for b in out} - dropped - open_, came - (passed & dropped) - open_


def unmeasured(bars: list[Bar], came: set[datetime], day: date, filt) -> bool:
    """Is a minute missing among the ranges of the session before by which the filter cuts the wicks of ``day``? The VWAP
    has them in it. ``bars``: what the filter handed on; ``came``: the minutes whose fate is known, or that had no trade."""
    if filt is None:
        return False
    tail = [b.ts for b in bars if b.ts.date() < day][-filt.ranges.maxlen:]
    if not tail:
        return False
    end = datetime.combine(tail[-1].date(), close_time(tail[-1].date()))
    return any(tail[0] + timedelta(minutes=i) not in came for i in range(int((end - tail[0]).total_seconds() // 60)))


def ready(strategy, bar: Bar, side: int) -> bool:
    """Has it at this bar what it decides by? Asked of its state, not of its signals: silence may be its answer."""
    after = copy.deepcopy(strategy)
    after.on_bar(bar, None)
    d = after.today[bar.symbol]
    check = int((bar.ts + timedelta(minutes=1) - datetime.combine(d.date, after.session_open)).total_seconds() // 60) // after.every
    return d.valid and d.prev_close is not None and after.sigma(bar.symbol, check) is not None and (side != 0 or d.vol > 0)


def by_area(strategy, bar: Bar, side: int) -> set[int]:
    """``answers`` without a VWAP. {1}: it leaves whatever the VWAP was, for a VWAP can only add a reason to leave."""
    bare = copy.deepcopy(strategy)
    d = bare.today.get(bar.symbol)
    if d is not None:
        d.pv = d.vol = 0.0
    return answers(bare, replace(bar, volume=0.0), side)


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


def differences(day: str, strategy, bars: list[Bar], events: list[dict], local, close: datetime, filt=None, silent=frozenset()) -> tuple[list[str], int]:
    """(what does not agree, [] when nothing; how many decisions are undecided). ``strategy``: a fresh one, as the
    bot makes it. ``bars``: its warm-up and that day, regular session. ``close``: the end of that session, New York.
    ``filt``: a fresh ``BarFilter`` of the bot. ``silent``: the minutes (their start, New York) proven to be without a trade."""
    tried, held, left, known = said(events, day, local)
    bars, sure, came = certain(bars, filt, silent)       # ``sure``: what the strategy got; ``came``: what it got, or did not, for certain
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
    whole = {k for k in warm(strategy, bell.date(), checks, sure) if bell in sure and bell + timedelta(minutes=EVERY * k - 1) in sure}
    cuts = unmeasured(bars, came | silent, bell.date(), filt)
    for b in bars:
        t = b.ts + timedelta(minutes=1)
        k = int((t - bell).total_seconds() // 60) // EVERY
        if b.ts.date() == bell.date() and k > seen and t < close - timedelta(minutes=5):
            seen = k
            now = next(((a, z) for a, z in held if a <= t < z), None)
            if k not in whole or not ready(strategy, b, 0 if now is None else 1):
                strategy.on_bar(b, None)
                continue
            hidden = False                                       # does the answer hang on a minute that nobody has?
            mine = tried.get(k, set())
            flat = lambda: mine <= answers(strategy, b, 0) - {0} if mine else 0 in answers(strategy, b, 0)  # noqa: E731, B023
            if now is None:
                good = flat()
            else:
                side = next((s for i in range(k - 1, -1, -1) for s in tried.get(i, ()) if bell + timedelta(minutes=EVERY * i) <= now[0] + timedelta(minutes=1)), 0)
                gone = any(timedelta(0) <= x - t <= WAIT for x in left)
                want = answers(strategy, b, side) if side else set()
                stopped = not gone and now[1] - t <= ACTS_WITHIN and not any(t <= x <= t + WAIT for x in other)
                fits = lambda w: 1 in w and flat() if stopped and (mine or 1 in w) else int(gone) in w and not mine  # noqa: E731, B023
                good = fits(want)
                gap = cuts or any(m not in came and m not in silent for m in (bell + timedelta(minutes=i) for i in range(int((t - bell).total_seconds() // 60))))
                if side and gap and by_area(strategy, b, side) != {1}:
                    either = {fits({0}), fits({1})}              # what is wrong, or right, at any VWAP is still judged
                    hidden, good = len(either) > 1, True in either
            if not hidden:
                replayed.add(k)
            if not good:
                if any(a <= t <= z and (first is None or first <= b.ts) for a, z, first in fixed):
                    undecided += 1
                else:
                    n += 1
        strategy.on_bar(b, None)
    n += sum(1 for k in tried if k not in checks)                          # tried at a check that the session never had
    return ([f"{n} decisions differ from the replay"] if n else []) + ([f"decisions_not_replayed at {close.isoformat()}"] if set(checks) - replayed else []) + ([f"{undecided} decisions undecided"] if undecided > MOST_UNDECIDED else []), undecided
