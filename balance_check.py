"""Running-balance reconciliation - the cheapest high-value correctness gate.

For each transaction in register order, the recorded balance should equal the
previous balance plus the signed amount, plus any adjustment:

    expected = prev_balance + amount + adjustment

An adjustment records the register's own arithmetic error: the amounts are
right but the balance written down isn't what they lead to.

Rejected entries are not part of the chain. When there's no earlier balance
(start of the register, or a page number is missing) or a number is
unreadable, balance_ok stays NULL.
"""

import dates
import db


def chain(conn) -> dict[str, dict]:
    """{row_uid: where the entry stands in the running balance}, in register
    order: row, prev_balance, expected, diff (written - expected; None when it
    can't be checked), start (nothing to check against), prev_uid, next_uid,
    page_break (text, when a page seems to be missing just before it)."""
    out: dict[str, dict] = {}
    prev, carry = None, None
    for r in db.all_transactions(conn):
        if r["status"] == "rejected":
            continue
        page_break = _page_break(prev, r)
        if prev is not None and prev["page_sequence"] is not None and \
                r["page_sequence"] is not None and \
                r["page_sequence"] - prev["page_sequence"] > 1:
            carry = None
        amount, balance = r["amount_cents"], r["balance_cents"]
        expected = None if carry is None or amount is None \
            else carry + amount + (r["adjustment_cents"] or 0)
        out[r["row_uid"]] = {
            "row": r, "prev_balance": carry, "expected": expected,
            "diff": None if expected is None or balance is None else balance - expected,
            "start": carry is None, "page_break": page_break,
            "prev_uid": prev["row_uid"] if prev is not None else None, "next_uid": None,
        }
        if prev is not None:
            out[prev["row_uid"]]["next_uid"] = r["row_uid"]
        # Unreadable balance: carry on from what it should have been.
        carry = balance if balance is not None else expected
        prev = r
    return out


def _page_break(prev, r) -> str | None:
    if prev is None or prev["source_page"] == r["source_page"]:
        return None
    a, b = prev["page_sequence"], r["page_sequence"]
    if a is not None and b is not None and b - a > 1:
        return f"page numbers jump from {a} to {b}"
    if prev["date"] and r["date"]:
        try:
            step = _days(prev["date"], r["date"])
        except ValueError:
            return None
        if step > MAX_DATE_GAP_DAYS:
            return f"there's a {step}-day gap in the dates"
    return None


def reconcile(conn) -> dict:
    """Recompute balance_ok for every transaction. Returns a summary dict."""
    links = chain(conn)
    checked = ok = failed = skipped = 0
    for r in db.all_transactions(conn):
        diff = links[r["row_uid"]]["diff"] if r["row_uid"] in links else None
        result = None if diff is None else int(diff == 0)
        if result is None:
            skipped += 1
        else:
            checked += 1
            ok += result
            failed += not result
        if r["balance_ok"] != result:
            db.update_transaction(conn, r["row_uid"], balance_ok=result)
    conn.commit()
    return {"checked": checked, "ok": ok, "failed": failed, "skipped": skipped}


def failures(conn) -> list:
    """Return transactions whose recorded balance did not reconcile."""
    return [r for r in db.all_transactions(conn) if r["balance_ok"] == 0]


def split_mismatches(conn) -> list:
    """Return transactions whose split amounts don't sum to the entry total.

    The splits analog of the balance check: SUM(split amounts) must equal the
    entry's amount_cents. Entries with any unreadable (NULL) split amount are
    skipped (we can't evaluate them), as are those with a NULL entry amount.
    """
    bad = []
    for r in db.all_transactions(conn):
        total = r["amount_cents"]
        if total is None:
            continue
        splits = db.get_splits(conn, r["row_uid"])
        if not splits or any(s["amount_cents"] is None for s in splits):
            continue
        if sum(s["amount_cents"] for s in splits) != total:
            bad.append(r)
    return bad


def sequence_gaps(conn) -> list[tuple[int, int]]:
    """Return (after, before) pairs where page_sequence skips a number.

    Cross-page balance carry assumes consecutive pages; a gap means a page is
    probably missing, which would make every downstream balance look wrong.
    """
    seqs = db.page_sequences(conn)
    gaps = []
    for a, b in zip(seqs, seqs[1:]):
        if b - a > 1:
            gaps.append((a, b))
    return gaps


# --- page-level checks: missing, duplicated or misordered pages -----------

# A later page whose first date is this many days before the previous page's
# last date is probably out of order; a jump of more than MAX_DATE_GAP_DAYS
# between pages suggests a missing page.
DATE_BACKSTEP_DAYS = 3
MAX_DATE_GAP_DAYS = 45


def _fingerprint(r):
    """(amount, balance) identifies an entry well enough to spot the same
    entry read twice; both must be present and the amount non-zero."""
    if r["amount_cents"] in (None, 0) or r["balance_cents"] is None:
        return None
    return (r["amount_cents"], r["balance_cents"])


def _pages(conn) -> list[tuple[str, int, list]]:
    """[(source_page, page_sequence, rows)] in register order."""
    # Group by page name, not by adjacency: two pages sharing a number come
    # back interleaved by entry_index.
    out = {}
    for r in db.all_transactions(conn):
        out.setdefault(r["source_page"], (r["source_page"], r["page_sequence"], []))[2].append(r)
    return list(out.values())


def _dates(rows) -> list[str]:
    return sorted(r["date"] for r in rows if dates.is_full(r["date"]))


def _days(a: str, b: str) -> int:
    from datetime import date
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def page_problems(conn) -> list[str]:
    """Human-readable warnings about the set of pages as a whole: two photos
    of the same page, a missing page, pages out of order, entries read twice,
    and amounts whose sign contradicts debit/credit."""
    problems = []
    pages = _pages(conn)

    # Two pages given the same number interleave their rows.
    by_seq = {}
    for name, seq, _ in pages:
        by_seq.setdefault(seq, []).append(name)
    for seq, names in sorted(by_seq.items()):
        if len(names) > 1:
            problems.append(f"Pages share number {seq}: {', '.join(names)} "
                            "(duplicate photo, or misnumbered).")

    # The same entries on two pages -> the same page photographed twice.
    prints = {name: {f for f in map(_fingerprint, rows) if f} for name, _, rows in pages}
    names = [p[0] for p in pages]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            shared = prints[a] & prints[b]
            if len(shared) >= 2:
                problems.append(f"{a} and {b} share {len(shared)} identical entries "
                                "(same page photographed twice?).")

    # An entry read twice on one page.
    for name, seq, rows in pages:
        seen = {}
        for r in rows:
            f = _fingerprint(r)
            if f and f in seen:
                problems.append(f"{name}: entry {r['entry_index']} repeats entry "
                                f"{seen[f]} (same amount and balance).")
            elif f:
                seen[f] = r["entry_index"]

    # Page-to-page continuity: the balance should carry over and dates should
    # move forward without a big jump. A break means a missing page, pages
    # out of order, or a misread balance at the page edge.
    for (pname, pseq, prows), (name, seq, rows) in zip(pages, pages[1:]):
        if pseq == seq:
            continue                          # already reported above
        last_bal = next((r["balance_cents"] for r in reversed(prows)
                         if r["balance_cents"] is not None), None)
        first = next((r for r in rows if r["amount_cents"] is not None
                      and r["balance_cents"] is not None), None)
        reasons = []
        if last_bal is not None and first is not None:
            expected = (last_bal + first["amount_cents"]
                        + (first["adjustment_cents"] or 0))
            if expected != first["balance_cents"]:
                reasons.append(f"balance doesn't carry over (expected "
                               f"{expected / 100:,.2f}, page shows "
                               f"{first['balance_cents'] / 100:,.2f})")
        pd, d = _dates(prows), _dates(rows)
        if pd and d:
            step = _days(pd[-1], d[0])
            if step < -DATE_BACKSTEP_DAYS:
                reasons.append(f"dates go backwards ({pd[-1]} -> {d[0]})")
            elif step > MAX_DATE_GAP_DAYS:
                reasons.append(f"{step}-day gap in dates ({pd[-1]} -> {d[0]})")
        if reasons:
            problems.append(f"Page {pseq} ({pname}) -> page {seq} ({name}): "
                            + "; ".join(reasons)
                            + " - missing page, wrong order, or misread balance?")

    for a, b in sequence_gaps(conn):
        problems.append(f"Page numbers jump from {a} to {b} (missing page?).")

    # Sign contradicts the debit/credit reading.
    for name, seq, rows in pages:
        for r in rows:
            amt, kind = r["amount_cents"], r["amount_kind"]
            if amt and ((kind == "credit" and amt < 0) or (kind == "debit" and amt > 0)):
                problems.append(f"{name}: entry {r['entry_index']} is marked {kind} "
                                f"but the amount is {amt / 100:,.2f}.")
    return problems
