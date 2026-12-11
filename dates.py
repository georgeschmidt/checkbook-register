"""Entry dates: always stored in full, as YYYY-MM-DD, or not at all.

Registers are usually written with only a month and day. The year comes from the
nearest dated entry in register order, because entries are written one after
another. Where there is no such entry close by, or the day is unreadable
("5/?"), the entry waits in the Totals step until the reviewer types the date.
"""

from __future__ import annotations

import re
from datetime import date

import db

MAX_DAYS_APART = 90        # further from its neighbour than this is a guess

_PARTS = re.compile(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{4}|\d{2}))?")


def is_full(text: str | None) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text or ""):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def parse(text: str | None, near: str | None = None) -> str | None:
    """'2026-05-11', '5/11/2026', '5/11/26', or '5/11' with the year taken from
    the full date `near`. None if that doesn't give a full date."""
    text = (text or "").strip()
    if is_full(text):
        return text
    m = _PARTS.fullmatch(text)
    if not m:
        return None
    month, day = int(m[1]), int(m[2])
    if m[3]:
        return _make(int(m[3]) + (2000 if len(m[3]) == 2 else 0), month, day)
    if not near:
        return None
    here = date.fromisoformat(near)
    options = [d for y in (here.year - 1, here.year, here.year + 1) if (d := _make(y, month, day))]
    apart = {d: abs((date.fromisoformat(d) - here).days) for d in options}
    best = min(options, key=apart.get, default=None)
    return best if best and apart[best] <= MAX_DAYS_APART else None


def _make(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def near(conn, row_uid: str) -> str | None:
    """The full date of the closest entry before this one, else after it."""
    before, seen = None, False
    for r in db.all_transactions(conn):
        if r["row_uid"] == row_uid:
            if before:
                return before
            seen = True
        elif is_full(r["date"]):
            if seen:
                return r["date"]
            before = r["date"]
    return None


def fill(conn) -> int:
    """Complete the dates that can be: what the reviewer typed, else what is
    written on the paper. Returns how many were filled in."""
    rows = db.all_transactions(conn)
    known = [r["date"] if is_full(r["date"]) else None for r in rows]
    n, before = 0, None
    for i, r in enumerate(rows):
        if known[i] is None:
            by = before or next((d for d in known[i + 1:] if d), None)
            known[i] = parse(r["date"] or r["raw_date"], by)
            if known[i]:
                db.log_correction(conn, r["row_uid"], "date", r["date"], known[i])
                db.update_transaction(conn, r["row_uid"], date=known[i])
                n += 1
        before = known[i] or before
    conn.commit()
    return n
