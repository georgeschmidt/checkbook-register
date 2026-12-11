"""Where each entry is in review.

    amounts     shown as "Totals": check the entry's total and balance until the
                running balance matches and the date is complete
    categories  the total is settled; confirm the category or splits
    approved / pushed / rejected

The stage is worked out, not stored. An approved entry whose balance stops
reconciling (because an earlier number was corrected) goes back to `amounts`,
and returns to `approved` by itself once the balance matches again.

An entry with a full date whose balance already matches skips Totals: there is
nothing to fix.
One that can't be checked (no earlier balance, or an unreadable number) waits
there until the reviewer locks it, and so does one the reviewer unlocked.
"""

import dates
import db

STAGES = ("amounts", "categories", "approved", "pushed", "rejected")


def splits_add_up(row, splits) -> bool:
    amts = [s["amount_cents"] for s in splits]
    return bool(amts) and None not in amts and sum(amts) == row["amount_cents"]


def is_blank_void(row) -> bool:
    """A voided check with no balance written beside it: nothing to check."""
    return row["amount_cents"] == 0 and row["balance_cents"] is None


def needs_date(row) -> bool:
    """No full date. A void (zero amount) doesn't need one."""
    return row["amount_cents"] != 0 and not dates.is_full(row["date"])


def stage(row, splits) -> str:
    if row["status"] in ("rejected", "pushed"):
        return row["status"]
    if row["balance_ok"] == 0 or needs_date(row):
        return "amounts"
    # 1: locked by the reviewer. 0: unlocked by the reviewer. None: neither.
    locked = row["amounts_locked"]
    if locked is None:
        locked = row["balance_ok"] == 1 or is_blank_void(row)
    if not locked:
        return "amounts"
    if row["status"] == "approved" and splits_add_up(row, splits):
        return "approved"
    return "categories"


def stage_of(conn, row_uid: str) -> str:
    return stage(db.get_transaction(conn, row_uid), db.get_splits(conn, row_uid))


def staged(conn) -> list[tuple]:
    """[(entry, its splits, its stage)] for every entry, in register order."""
    rows = db.all_transactions(conn)
    splits = db.splits_by_rows(conn, [r["row_uid"] for r in rows])
    return [(r, splits[r["row_uid"]], stage(r, splits[r["row_uid"]])) for r in rows]


def counts(conn) -> dict[str, int]:
    out = dict.fromkeys(STAGES, 0)
    for _r, _s, st in staged(conn):
        out[st] += 1
    return out
