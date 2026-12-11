"""The learning loop: turn human-confirmed categories into tier-1 rules.

rebuild_rules() derives the payee -> category rules from the approved entries.
It runs whenever an entry is approved, reopened, rejected or deleted, so each
entry counts once and an entry that goes away takes its lesson with it. Field
edits are logged for an audit trail.
"""

from collections import Counter

import db
import embeddings
from textnorm import normalize_payee


def apply_splits(conn, row_uid: str, splits: list[dict],
                 require_sum: bool = True) -> list:
    """User set/confirmed the split breakdown for entry `row_uid` in review.

    `splits` is an ordered list of {amount_cents:int, category:str|None,
    notes:str|None}. Enforces that split amounts sum to the entry total, replaces
    the entry's splits, and logs the change. A split left as suggested keeps its
    category_src until approval; a changed one becomes 'manual'. Learning happens
    on approval (rebuild_rules), not here. Raises ValueError on an empty set, an
    unreadable amount, or a sum mismatch. Returns the stored split rows.
    """
    tx = db.get_transaction(conn, row_uid)
    if tx is None:
        return []

    if not splits:
        raise ValueError("at least one split is required")
    amounts = [s.get("amount_cents") for s in splits]
    if any(a is None for a in amounts):
        raise ValueError("every split needs a readable amount")
    # Review saves work in progress with require_sum=False (the Splits tally
    # already shows the gap); approval still insists the splits add up.
    total = tx["amount_cents"]
    if require_sum and total is not None and sum(amounts) != total:
        raise ValueError(
            f"splits sum to {sum(amounts)} but the entry total is {total}"
        )

    old = db.get_splits(conn, row_uid)
    kept = {(s["amount_cents"], s["category"]): s["category_src"] for s in old} \
        if len(old) == len(splits) else {}
    norm = []
    for s in splits:
        cat = (s.get("category") or "").strip() or None
        norm.append({
            "amount_cents": s["amount_cents"],
            "category": cat,
            "category_src": kept.get((s["amount_cents"], cat), "manual"),
            "notes": (s.get("notes") or "").strip() or None,
        })

    before = _splits_repr(old)
    db.replace_splits(conn, row_uid, norm)
    after = _splits_repr(db.get_splits(conn, row_uid))
    if before != after:
        db.log_correction(conn, row_uid, "splits", before, after)

    conn.commit()
    return db.get_splits(conn, row_uid)


def rebuild_rules(conn) -> int:
    """Derive the payee -> category rules from approved single-split entries:
    the payee's most common category (the latest one on a tie). Split
    entries never become payee rules. Returns the number of rules."""
    seen: dict[str, list[str]] = {}
    for r in conn.execute(
            "SELECT t.payee_norm, MIN(s.category) AS cat FROM transactions t "
            "JOIN splits s USING(row_uid) WHERE t.status IN ('approved', 'pushed') "
            "AND t.payee_norm <> '' GROUP BY t.row_uid "
            "HAVING COUNT(*) = 1 AND MIN(s.category) IS NOT NULL "
            "ORDER BY t.page_sequence, t.entry_index"):
        seen.setdefault(r["payee_norm"], []).append(r["cat"])
    had = {r["payee_norm"]: r["category"] for r in db.all_payee_rules(conn)}
    conn.execute("DELETE FROM payee_map WHERE source = 'learned'")
    for payee, cats in seen.items():
        counts = Counter(cats)
        last = {c: i for i, c in enumerate(cats)}
        best = max(counts, key=lambda c: (counts[c], last[c]))
        conn.execute(
            "INSERT OR REPLACE INTO payee_map(payee_norm, category, hit_count, source, "
            "updated_at) VALUES(?,?,?,'learned',?)", (payee, best, counts[best], db.now_iso()))
        if had.get(payee) != best:
            embeddings.remember(conn, payee, best)
    conn.execute("DELETE FROM payee_vectors WHERE payee_norm NOT IN "
                 "(SELECT payee_norm FROM payee_map)")
    conn.commit()
    return len(seen)


def _splits_repr(rows) -> str:
    """Compact, order-stable rendering of a split set for the correction log."""
    from money import format_cents
    return " | ".join(
        f"{format_cents(r['amount_cents'])}:{r['category'] or '(none)'}" for r in rows
    )


def apply_field_edits(conn, row_uid: str, edits: dict) -> dict:
    """Apply edited transaction fields from the review UI and log each change.

    `edits` may contain: date, check_number, payee, amount_cents, balance_cents,
    raw_date, raw_amount, raw_balance, amount_kind, intake_notes.
    Editing payee refreshes payee_norm. Returns the changed fields.
    """
    row = db.get_transaction(conn, row_uid)
    if row is None:
        return {}

    changed = {}
    for field, new_value in edits.items():
        old_value = row[field] if field in row.keys() else None
        if old_value == new_value:
            continue
        changed[field] = new_value
        db.log_correction(conn, row_uid, field, old_value, new_value)

    if not changed:
        return {}

    if "payee" in changed:
        changed["payee_norm"] = normalize_payee(changed["payee"])

    db.update_transaction(conn, row_uid, **changed)
    if "amount_cents" in changed:
        _fit_splits(conn, row_uid)
    conn.commit()
    return changed


def _fit_splits(conn, row_uid: str) -> None:
    """The entry's amount changed: a single split follows it; a breakdown that
    was read from the intake notes is worked out again. Splits set or noted by the
    reviewer, or set by Claude, stay, and the Categories step shows that they no longer add up."""
    import splitprop
    tx = db.get_transaction(conn, row_uid)
    splits = db.get_splits(conn, row_uid)
    if len(splits) == 1:
        conn.execute("UPDATE splits SET amount_cents = ?, updated_at = ? WHERE row_uid = ?",
                     (tx["amount_cents"], db.now_iso(), row_uid))
    elif all(s["category_src"] in (None, "proposed") and not s["notes"] for s in splits):
        prop = splitprop.propose(conn, tx["payee"], tx["intake_notes"], tx["amount_cents"])
        db.replace_splits(conn, row_uid, prop or [{"amount_cents": tx["amount_cents"]}])
