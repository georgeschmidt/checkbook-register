"""How sure the app is about an entry before a person has looked at it.

For display only: nothing is approved because of it. Two parts, and the overall
level is the lower of them:

  balance   high    the entry and the next one reconcile exactly as read
            medium  this one does, the next doesn't
            low     it doesn't, or there was nothing to check against
            Set once, at intake, from the numbers as Claude read them.
  category  high    a known payee always given the same category, or a payee
                    name very close to one
            medium  a looser name match, a payee with mixed history, or
                    Claude's suggestion
            low     no suggestion, or any split breakdown
            Follows the suggestion until the reviewer changes or approves it.

The levels come from replaying this register's own history: the "high" category
signals agreed with the reviewer 59 times out of 61, split breakdowns that add
up with every category filled only 5 times out of 9.

Stored as JSON in transactions.suggestion, with the suggested splits, so
track_record() can compare what was suggested with what was approved.
"""

import json

import balance_check
import db
import workflow

LEVELS = ("low", "medium", "high")


def load(row) -> dict:
    try:
        return json.loads(row["suggestion"]) if row["suggestion"] else {}
    except ValueError:
        return {}


def why(score: dict) -> str:
    return "; ".join(score[p]["why"] for p in ("balance", "category") if score.get(p))


def score_all(conn) -> int:
    """Score every entry awaiting review. Returns how many there are."""
    links = balance_check.chain(conn)
    mixed = _mixed_payees(conn)
    rules = {r["payee_norm"]: r["hit_count"] for r in db.all_payee_rules(conn)}
    n = 0
    for row, splits, _stage in workflow.staged(conn):
        if row["status"] != "needs_review":
            continue
        n += 1
        score = load(row)
        if "balance" not in score:
            score["balance"] = _balance(links, row["row_uid"])
        if all(s["category_src"] != "manual" for s in splits):
            score["category"] = _category(row, splits, mixed, rules)
            score["splits"] = [[s["amount_cents"], s["category"]] for s in splits]
        parts = [score[p]["level"] for p in ("balance", "category") if p in score]
        score["level"] = min(parts, key=LEVELS.index)
        text = json.dumps(score)
        if text != row["suggestion"]:
            db.update_transaction(conn, row["row_uid"], suggestion=text)
    conn.commit()
    return n


def _part(level: str, why: str) -> dict:
    return {"level": level, "why": why}


def _balance(links: dict, uid: str) -> dict:
    here = links[uid]
    if here["diff"] is None:
        return _part("low", "no earlier balance to check against" if here["start"]
                     else "amount or balance unreadable")
    if here["diff"]:
        return _part("low", "balance doesn't match as read")
    following = links.get(here["next_uid"])
    if following and following["diff"]:
        return _part("medium", "balance matches, but the next entry's doesn't")
    return _part("high", "balance matches")


def _category(row, splits, mixed: set, rules: dict) -> dict:
    if len(splits) != 1:
        if not workflow.splits_add_up(row, splits):
            return _part("low", "split breakdown doesn't add up")
        if any(not s["category"] for s in splits):
            return _part("low", "split breakdown with a category missing")
        return _part("low", "split breakdown: always worth checking")
    s = splits[0]
    if not s["category"]:
        return _part("low", "no category suggestion")
    src = s["category_src"]
    if src == "exact":
        if row["payee_norm"] in mixed:
            return _part("medium", "this payee has had different categories")
        n = rules.get(row["payee_norm"], 0)
        return _part("high", f"known payee, same category {n} time{'' if n == 1 else 's'}")
    if src == "fuzzy":
        return _part("high", "payee name very close to a known one")
    if src == "claude":
        return _part("medium", "category suggested by Claude")
    return _part("medium", "payee name similar to a known one")


def _mixed_payees(conn) -> set:
    """Payees whose approved entries don't all have one and the same category."""
    return {r["payee_norm"] for r in conn.execute(
        "SELECT t.payee_norm FROM transactions t JOIN splits s USING(row_uid) "
        "WHERE t.status IN ('approved', 'pushed') GROUP BY t.payee_norm "
        "HAVING COUNT(DISTINCT s.category) > 1")}


def track_record(conn) -> dict[str, dict]:
    """{level: {approved, unchanged}}: of the approved entries that had a score,
    how many were approved exactly as read and suggested."""
    out = {lv: {"approved": 0, "unchanged": 0} for lv in reversed(LEVELS)}
    for row, splits, stage in workflow.staged(conn):
        score = load(row)
        if stage not in ("approved", "pushed") or "splits" not in score:
            continue
        final = [[s["amount_cents"], s["category"]] for s in splits]
        same = (row["amount_cents"] == row["read_amount_cents"]
                and row["balance_cents"] == row["read_balance_cents"]
                and not row["adjustment_cents"]
                and sorted(final, key=str) == sorted(score["splits"], key=str))
        out[score["level"]]["approved"] += 1
        out[score["level"]]["unchanged"] += same
    return out
