"""The sessions of the New York Stock Exchange, from its published holiday rules, not from any data file."""
from datetime import date, timedelta

SPECIAL = {date(2018, 12, 5): "mourning for G. H. W. Bush", date(2025, 1, 9): "mourning for J. Carter"}


def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    x = h + m - 7 * n + 114
    return date(y, x // 31, x % 31 + 1)


def nth(y, m, weekday, n):
    d = date(y, m, 1)
    d += timedelta((weekday - d.weekday()) % 7 + 7 * (n - 1))
    return d


def holidays(y):
    may = date(y, 5, 31)
    out = {nth(y, 1, 0, 3), nth(y, 2, 0, 3), easter(y) - timedelta(2), may - timedelta(may.weekday()), nth(y, 9, 0, 1), nth(y, 11, 3, 4)}
    for m, d in ((1, 1), (6, 19), (7, 4), (12, 25)):
        x = date(y, m, d)
        if m == 6 and y < 2022:
            continue
        if x.weekday() == 5:
            if m != 1:                                                                    # a New Year on a Saturday is not made up for
                out.add(x - timedelta(1))
        else:
            out.add(x + timedelta(x.weekday() == 6))
    return out | {d for d in SPECIAL if d.year == y}


def sessions(first, last):
    d, end, out, off = date.fromisoformat(first), date.fromisoformat(last), [], {}
    while d <= end:
        if d.weekday() < 5 and d not in off.setdefault(d.year, holidays(d.year)):
            out.append(d.isoformat())
        d += timedelta(1)
    return out


def short_days(y):
    """Closed at 13:00: the day after Thanksgiving, the eve of Christmas and of 4 July, when they are sessions (and not themselves the day off)."""
    out = {nth(y, 11, 3, 4) + timedelta(1), date(y, 12, 24), date(y, 7, 3)}
    return {d.isoformat() for d in out if d.weekday() < 5 and d not in holidays(y)}


SHORT = frozenset(d for y in range(2016, 2028) for d in short_days(y))
