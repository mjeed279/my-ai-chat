"""When does the regular session end? 16:00 New York, or 13:00 on NYSE's half days.

The feeds go on printing after an early close, and ``alpaca_data.to_session_rows`` (frozen by the
registered results) keeps everything before 16:00. Such a print is not the session's close: on
2025-12-24 it moved the "previous close" of the paper strategy by 13 bps. Whoever reads bars drops
them here; ``confirm.sessions`` and ``shadow.in_session`` do the same from their own calendars.

A rule, not a request: the live runner must not depend on one more answer. The tests compare it
with the exchange's calendar of 2016-2026. An unscheduled early close is not known here.
"""

from __future__ import annotations

from datetime import date, time, timedelta

EARLY, REGULAR = time(13, 0), time(16, 0)


def close_time(d: date) -> time:
    """Half days: the day after Thanksgiving; December 24 and July 3 when they fall on Monday to
    Thursday (on a Friday they are the holiday itself, moved from the Saturday)."""
    thanksgiving = date(d.year, 11, 1) + timedelta(days=(3 - date(d.year, 11, 1).weekday()) % 7 + 21)
    half = d == thanksgiving + timedelta(days=1) or ((d.month, d.day) in ((12, 24), (7, 3)) and d.weekday() < 4)
    return EARLY if half else REGULAR


def regular(bars: list) -> list:
    """The bars without the prints after the close."""
    return [b for b in bars if b.ts.time() < close_time(b.ts.date())]
