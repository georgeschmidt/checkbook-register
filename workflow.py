"""Where each entry is in review.

    amounts     check the amount and balance until the running balance matches
    categories  amounts are locked; confirm the category or splits
    approved / pushed / rejected

The stage is worked out, not stored. An approved entry whose balance stops
reconciling (because an earlier number was corrected) goes back to `amounts`,
and returns to `approved` by itself once the balance matches again.
"""

import db

STAGES = ("amounts", "categories", "approved", "pushed", "rejected")


def splits_add_up(row, splits) -> bool:
    amts = [s["amount_cents"] for s in splits]
    return bool(amts) and None not in amts and sum(amts) == row["amount_cents"]


def stage(row, splits) -> str:
    if row["status"] in ("rejected", "pushed"):
        return row["status"]
    if not row["amounts_locked"] or row["balance_ok"] == 0:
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
