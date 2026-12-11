"""Reports: approved entries between two dates, grouped and sorted by category.

One line per split (and per balance adjustment), as in the Ledger. An entry
with no full date can't be placed in a date range, so it is listed separately
instead of being left out silently.
"""

from __future__ import annotations

import csv
import io
from datetime import date

import dates
import db
import ledger
import workflow
from money import format_cents

NO_CATEGORY = "(no category)"


def _day(text: str | None) -> str | None:
    """A date as YYYY-MM-DD, None if blank. Raises ValueError if it isn't one."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(f"not a date: {text}") from None


def _add_up(lines: list[dict]) -> dict:
    """Debits are negative, as everywhere in the app."""
    amounts = [x["amount"] for x in lines]
    return {"count": len(lines), "debit": sum(a for a in amounts if a < 0),
            "credit": sum(a for a in amounts if a > 0), "net": sum(amounts)}


def build(conn, start: str | None = None, end: str | None = None) -> dict:
    """{start, end, groups: [{group, categories: [{category, lines, totals…}],
    totals…}], total, undated, waiting}. Amounts are in cents. Both dates are
    included in the range; leave one out for no limit."""
    start, end = _day(start), _day(end)
    if start and end and start > end:
        raise ValueError("the start date is after the end date")
    group_of = db.category_group_map(conn)
    by_category: dict[str, list] = {}
    undated, waiting = [], 0
    for e, splits, stage in workflow.staged(conn):
        if stage == "rejected":
            continue
        day = e["date"] if dates.is_full(e["date"]) else None
        if workflow.needs_date(e):
            undated.append({"where": f"p{e['page_sequence']}.{e['entry_index']}",
                            "raw_date": e["raw_date"] or "", "payee": e["payee"] or "",
                            "amount": (e["amount_cents"] or 0) + (e["adjustment_cents"] or 0)})
            continue
        if day and ((start and day < start) or (end and day > end)):
            continue
        if stage not in ("approved", "pushed"):
            waiting += 1
            continue
        where = f"p{e['page_sequence']}.{e['entry_index']}"
        if not day:                            # an undated void
            continue
        for s in [*splits, *ledger.adjustment_split(conn, e, splits)]:
            if not s["amount_cents"]:
                continue
            by_category.setdefault(s["category"] or "", []).append({
                "date": day, "where": where, "check_number": e["check_number"] or "",
                "payee": e["payee"] or "", "notes": s["notes"] or "",
                "amount": s["amount_cents"]})

    # By group, then category; anything without a category comes last.
    groups: dict[str, list] = {}
    order = sorted(by_category, key=lambda c: (not c, (group_of.get(c) or c).lower(), c.lower()))
    for name in order:
        lines = sorted(by_category[name], key=lambda x: x["date"])    # keeps register order
        groups.setdefault(group_of.get(name) or name, []).append(
            {"category": name or NO_CATEGORY, **_add_up(lines), "lines": lines})
    every = [x for lines in by_category.values() for x in lines]
    return {"start": start, "end": end, "total": _add_up(every),
            "groups": [{"group": g or NO_CATEGORY, "categories": cats,
                        **_add_up([x for c in cats for x in c["lines"]])}
                       for g, cats in groups.items()],
            "undated": undated, "waiting": waiting}


def to_csv(report: dict, view: str) -> str:
    """The 'summary' or 'transactions' view as CSV, without subtotal rows so it
    can be added up in a spreadsheet."""
    if view not in ("summary", "transactions"):
        raise ValueError(f"unknown report: {view}")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["group", "category", "transactions", "debit", "credit", "net"]
               if view == "summary" else
               ["group", "category", "date", "check_number", "payee", "notes", "amount", "page"])
    for g in report["groups"]:
        for c in g["categories"]:
            if view == "summary":
                w.writerow([g["group"], c["category"], c["count"],
                            *(format_cents(c[k]) for k in ("debit", "credit", "net"))])
                continue
            for x in c["lines"]:
                w.writerow([g["group"], c["category"], x["date"], x["check_number"],
                            x["payee"], x["notes"], format_cents(x["amount"]), x["where"]])
    return buf.getvalue()
