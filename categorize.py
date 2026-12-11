"""Hybrid escalating categorization engine.

For each uncategorized transaction still awaiting review, try in order and stop at the
first confident hit:

  1. exact     - learned payee_map rule (payee_norm match)
  2. fuzzy     - rapidfuzz token_sort_ratio against known payees
  3. embedding - cosine NN over payee_vectors (optional, off by default)
  4. escalate  - hand unresolved payees to Claude via a file drop

Auto-accepted categories are written straight to the row. "suggest" hits and
escalations are recorded but left for the human to confirm in review, after
which learn.apply_* turns them into tier-1 exact rules.
"""

import json

import config
import db
import embeddings
from textnorm import normalize_payee

try:
    from rapidfuzz import process, fuzz
    RAPIDFUZZ_AVAILABLE = True
except Exception:  # pragma: no cover
    process = fuzz = None
    RAPIDFUZZ_AVAILABLE = False


def categorize_one(conn, payee_norm: str) -> dict:
    """Resolve a single normalised payee. Returns a decision dict:

        {category, source, score, decision}
    decision is one of: 'accept' | 'suggest' | 'escalate'
    """
    if not payee_norm:
        return _d(None, "none", 0.0, "escalate")

    # Tier 1: exact learned rule.
    exact = db.get_payee_category(conn, payee_norm)
    if exact:
        return _d(exact, "exact", 1.0, "accept")

    # Tier 2: fuzzy match against known payees.
    rules = db.all_payee_rules(conn)
    if rules and RAPIDFUZZ_AVAILABLE:
        choices = {r["payee_norm"]: r["category"] for r in rules}
        match = process.extractOne(
            payee_norm, list(choices.keys()), scorer=fuzz.token_sort_ratio
        )
        if match:
            name, score, _ = match
            if score >= config.FUZZY_ACCEPT:
                return _d(choices[name], "fuzzy", score / 100.0, "accept")
            if score >= config.FUZZY_SUGGEST:
                return _d(choices[name], "fuzzy", score / 100.0, "suggest")

    # Tier 3: embeddings (optional).
    near = embeddings.nearest(conn, payee_norm)
    if near:
        cat, sim = near
        if sim >= config.EMBED_ACCEPT:
            return _d(cat, "embedding", sim, "accept")
        return _d(cat, "embedding", sim, "suggest")

    # Tier 4: needs Claude.
    return _d(None, "none", 0.0, "escalate")


# Suggestions the local tiers made; they are worked out afresh on every run, so
# they follow the learned rules. Claude's are kept unless a confident rule exists.
_LOCAL_SRC = {"exact", "fuzzy", "embedding", "suggest_fuzzy", "suggest_embedding"}


def _candidate_entries(conn) -> list:
    """Only entries awaiting review: confirmed categories are never touched."""
    return db.transactions_by_status(conn, "needs_review")


def run(conn, escalate: bool = True) -> dict:
    """Suggest a category for every simple entry awaiting review that the
    reviewer hasn't categorized. With `escalate`, the unresolved ones are
    written to a file for Claude. Returns a summary.

    Auto-tiers only touch entries that have exactly one split (a
    payee resolves to a single category). Entries that are already split (e.g. by
    Claude or by hand in review) are left alone. The category vocabulary is the
    app's own list (edited on the dashboard's Categories page).
    """
    candidates = _candidate_entries(conn)
    splits_map = db.splits_by_rows(conn, [r["row_uid"] for r in candidates])

    considered = accepted = suggested = 0
    escalate_entries = []

    for r in candidates:
        splits = splits_map.get(r["row_uid"], [])
        if len(splits) != 1:
            continue
        split = splits[0]
        src = split["category_src"]
        if split["category"] and src != "claude" and src not in _LOCAL_SRC:
            continue                                  # set by the reviewer
        considered += 1
        decision = categorize_one(conn, r["payee_norm"])
        if split["category"] and src == "claude" and decision["decision"] != "accept":
            continue
        if decision["decision"] == "accept":
            db.set_split_category(
                conn, split["split_uid"], decision["category"], decision["source"]
            )
            accepted += 1
        elif decision["decision"] == "suggest":
            db.set_split_category(conn, split["split_uid"], decision["category"],
                                  f"suggest_{decision['source']}")
            suggested += 1
        else:
            if split["category"]:                     # its rule no longer exists
                db.set_split_category(conn, split["split_uid"], None, None)
            escalate_entries.append(r)

    conn.commit()

    escalation_file = None
    if escalate and escalate_entries:
        escalation_file = _write_escalation(conn, escalate_entries)

    return {
        "considered": considered,
        "accepted": accepted,
        "suggested": suggested,
        "escalated": len(escalate_entries),
        "escalation_file": str(escalation_file) if escalation_file else None,
    }


def apply_claude_suggestions(conn, path) -> dict:
    """Re-ingest a Claude-written category file from inbox-cat/.

    Preferred (entry-oriented) shape — a per-entry category OR a split breakdown:
        {"results": [
            {"row_uid": "...", "category": "Groceries"},
            {"row_uid": "...", "splits": [
                {"amount": "-150.00", "category": "Groceries"},
                {"amount": "-50.00",  "category": "Household"}]}]}
    Split amounts must sum to the entry total and every category must be in the
    active vocabulary, else the item is rejected and reported. The legacy
    payee-oriented shape {"suggestions": [{"payee", "category"}]} is still accepted.
    """
    from pathlib import Path
    from money import parse_cents
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    valid = set(db.active_categories(conn))

    applied = rejected = 0
    rejected_items = []

    def _reject(**info):
        nonlocal rejected
        rejected += 1
        rejected_items.append(info)

    # Preferred: entry-oriented results (single category or a split breakdown).
    for res in data.get("results", []):
        row_uid = (res.get("row_uid") or "").strip()
        tx = db.get_transaction(conn, row_uid) if row_uid else None
        if tx is None:
            _reject(row_uid=row_uid, reason="unknown entry")
            continue
        if tx["status"] != "needs_review" or any(
                s["category_src"] == "manual" for s in db.get_splits(conn, row_uid)):
            _reject(row_uid=row_uid, reason="already reviewed")
            continue

        if "splits" in res:
            parsed, bad = [], None
            for s in res["splits"]:
                cents = parse_cents(s.get("amount"))
                cat = (s.get("category") or "").strip()
                if cents is None:
                    bad = f"unreadable amount {s.get('amount')!r}"
                    break
                if cat not in valid:
                    bad = f"category {cat!r} not allowed"
                    break
                parsed.append({"amount_cents": cents, "category": cat,
                               "category_src": "claude"})
            if bad:
                _reject(row_uid=row_uid, reason=bad)
                continue
            if tx["amount_cents"] is not None and \
                    sum(p["amount_cents"] for p in parsed) != tx["amount_cents"]:
                _reject(row_uid=row_uid, reason="splits do not sum to entry total")
                continue
            typed = [s["notes"] for s in db.get_splits(conn, row_uid) if s["notes"]]
            if typed and parsed:                   # the user's notes outlive a new breakdown
                parsed[0]["notes"] = "; ".join(typed)
            db.replace_splits(conn, row_uid, parsed)
            applied += 1
        else:
            cat = (res.get("category") or "").strip()
            if cat not in valid:
                _reject(row_uid=row_uid, reason=f"category {cat!r} not allowed")
                continue
            splits = db.get_splits(conn, row_uid)
            if len(splits) == 1:
                db.set_split_category(conn, splits[0]["split_uid"], cat, "claude")
                applied += 1
            else:
                _reject(row_uid=row_uid,
                        reason="entry has multiple splits; expected a 'splits' list")

    # Legacy: payee-oriented suggestions applied to simple uncategorized entries.
    for s in data.get("suggestions", []):
        payee_norm = normalize_payee(s.get("payee", s.get("payee_norm", "")))
        category = (s.get("category") or "").strip()
        if not payee_norm or category not in valid:
            _reject(payee=payee_norm, category=category)
            continue
        for r in _candidate_entries(conn):
            if r["payee_norm"] != payee_norm:
                continue
            splits = db.get_splits(conn, r["row_uid"])
            if len(splits) == 1 and not splits[0]["category"]:
                db.set_split_category(conn, splits[0]["split_uid"], category, "claude")
                applied += 1

    conn.commit()
    return {"applied": applied, "rejected": rejected, "rejected_items": rejected_items}


# --- helpers --------------------------------------------------------------

def _d(category, source, score, decision) -> dict:
    return {"category": category, "source": source,
            "score": round(score, 3), "decision": decision}


def _write_escalation(conn, entries):
    """Write an entry-oriented escalation file. Each entry carries its description
    (payee + notes + raw amount + total) so Claude can either pick one category or
    read the description and propose a split breakdown that sums to the total."""
    from money import format_cents
    config.INBOX_CAT_DIR.mkdir(parents=True, exist_ok=True)
    out = config.INBOX_CAT_DIR / "needs-category.json"
    payload = {
        "instructions": (
            "For each entry, read its description (payee + notes) and choose "
            "exactly one category from 'categories'. If the description shows the "
            "amount is split across categories, instead return a 'splits' list "
            "whose signed amounts sum to the entry 'amount'. Reply by writing a "
            "file with the same name plus '.reply.json' containing {'results': "
            "[{'row_uid': ..., 'category': ...}  OR  {'row_uid': ..., 'splits': "
            "[{'amount': ..., 'category': ...}]}]}."
        ),
        "categories": db.active_categories(conn),
        "entries": [
            {
                "row_uid": r["row_uid"],
                "payee": r["payee"],
                "payee_norm": r["payee_norm"],
                "notes": r["intake_notes"],
                "raw_amount": r["raw_amount"],
                "amount": format_cents(r["amount_cents"]),
                "amount_cents": r["amount_cents"],
            }
            for r in entries
        ],
    }
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out
