"""Heuristic split proposer.

Reads an entry's description (notes + payee) for a breakdown of its total into
sub-amounts, e.g. the monthly credit-card line

    "Breakdown: Food 412.35 Misc 86.20 Books 47.50 Medical 310.95 ..."

and proposes one split per amount, with a category guessed from the label
written next to it.

Finding the breakdown
  Claude's notes often contain other numbers too (a carried-in balance, a
  check "2500.00 - 857.00 = 1643.00", "(possibly 47.80)"). So instead of
  requiring every number to add up, we look for the amounts that do:
    1. the longest run of consecutive amounts that sums to the total,
    2. else the largest set of amounts that sums to the total,
  trying the "(possibly X)" alternatives Claude noted for a digit.
  If nothing sums exactly but there's a labelled breakdown of 2+ amounts
  within 10% of the total (usually one misread digit), it is still proposed,
  with a note saying how far off it is. The review screen shows the mismatch
  and won't approve until the splits add up, so the reviewer just fixes the
  digit instead of typing every row.

Guessing categories
  1. A label that is a category's name ("Food", "Charity").
  2. Labels learned from splits the reviewer confirmed: each confirmed
     multi-split entry pairs the amounts in its notes with the categories the
     reviewer chose (e.g. "Gas" -> Auto, "Internet" -> Utilities).
  3. Otherwise, the label is matched loosely against category names/descriptions.
  A category is filled only on a confident match; otherwise left blank.

This is a *proposal*: the reviewer confirms/edits in the review UI. `run`
never touches an approved/pushed entry or one with a split the reviewer set
by hand. No Claude round-trip is involved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations, product

import config
import db
from money import format_cents

try:
    from rapidfuzz import fuzz
    RAPIDFUZZ_AVAILABLE = True
except Exception:  # pragma: no cover
    fuzz = None
    RAPIDFUZZ_AVAILABLE = False

# A money-looking number not glued to letters or slashes ("A12", "101/102",
# "10/3" are not amounts): 1,203.55 / 1203.55 / 150
_NUM = re.compile(r"(?<![\w/.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?![\w/]|\.\d)")
# Where a label starts: after a number or one of these.
_DELIM = re.compile(r"[,;:+=()\[\]|]")
# "(possibly 47.80)", "or 3.80", "vs 40.00": an alternative reading of the
# amount just before it.
_ALT_CUE = re.compile(r"(possibly|maybe|or|vs\.?|could be|perhaps)\s*$", re.I)

# Labels that mark a number as structural (a balance, a page reference) rather
# than a breakdown line item.
_STOPWORDS = {
    "balance", "bal", "carried", "carried-in", "carryin", "carry", "carryover",
    "note", "page", "p", "gap", "close", "open", "subtotal", "total", "sum",
    "carry-in", "prior", "closing", "opening", "matches", "entry", "chain",
    "check", "ck", "gives", "is", "was", "reads", "read", "of",
    "amount", "amounts", "digit", "digits", "discrepancy", "difference", "diff",
    "to", "by", "be", "at", "as", "from", "than", "implies", "giving", "makes",
}
_FILLER = {"breakdown", "written", "second", "line", "multi-line", "multi",
           "with", "component", "components", "on", "the", "and", "partial",
           "per", "see", "then", "breakdown:"}

MAX_SUBSET_ITEMS = 16      # exhaustive subset search above this is too slow
NEAR_MISS = 0.10           # propose an unbalanced breakdown within 10% of total


@dataclass
class Item:
    cents: int             # unsigned magnitude
    label: str             # words written next to it ("Books", "Car/Gas")
    pos: int               # position in the text
    alts: list = field(default_factory=list)   # other readings, in cents


# --- reading the description ------------------------------------------------

def _to_cents(whole: str, frac: str | None) -> int:
    w = int(whole.replace(",", ""))
    f = (frac or ".00")[1:].ljust(2, "0")
    return w * 100 + int(f)


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z/&'.-]*", text)


def _label_before(text: str, start: int, prev_end: int) -> str:
    seg = text[prev_end:start]
    cut = max((m.end() for m in _DELIM.finditer(seg)), default=0)
    words = [w.strip(".") for w in _words(seg[cut:])]
    words = [w for w in words if w.lower() not in _FILLER]
    return " ".join(words[-3:])


def _label_after(text: str, end: int, next_start: int) -> str:
    seg = text[end:next_start]
    m = _DELIM.search(seg)
    words = [w.strip(".") for w in _words(seg[:m.start()] if m else seg)]
    return " ".join(w for w in words if w.lower() not in _FILLER)[:40]


def read_items(text: str | None) -> list[Item]:
    """Amounts in `text`, each with the label written next to it. A number
    introduced by "possibly"/"or"/... is recorded as an alternative reading of
    the amount before it, not as an item of its own."""
    text = text or ""
    matches = list(_NUM.finditer(text))
    if not matches:
        return []
    # Layout: "Food 412.35 ..." (label first) vs "150 groceries 50 ..." (number
    # first) decided by whether the first number has words before it.
    label_first = bool(_label_before(text, matches[0].start(), 0))
    items: list[Item] = []
    prev_end = 0
    for k, m in enumerate(matches):
        cents = _to_cents(m.group(1), m.group(2))
        before = text[prev_end:m.start()]
        if items and _ALT_CUE.search(before.rstrip(" (")):
            items[-1].alts.append(cents)
            prev_end = m.end()
            continue
        if label_first:
            label = _label_before(text, m.start(), prev_end)
        else:
            nxt = matches[k + 1].start() if k + 1 < len(matches) else len(text)
            label = _label_after(text, m.end(), nxt)
        items.append(Item(cents, label, m.start()))
        prev_end = m.end()
    return items


def _usable(items: list[Item], total: int) -> list[Item]:
    """Line-item candidates: labelled ("Food 412.35"), non-zero, not a
    restated total or a structural number ("balance 2500.00", "digit 3")."""
    out = []
    for it in items:
        if not it.label:
            continue
        last = it.label.split()[-1].lower()
        if it.cents == 0 or last in _STOPWORDS:
            continue
        if it.cents == total:            # a restated total ("... = 857.00")
            continue
        out.append(it)
    return out


# --- choosing the breakdown ---------------------------------------------------

def _readings(group: list[Item]):
    """Every combination of each item's value and its alternatives (bounded)."""
    choices = [[it.cents] + it.alts[:2] for it in group]
    if sum(len(c) > 1 for c in choices) > 4:
        choices = [[it.cents] for it in group]
    return product(*choices)


def _exact(group: list[Item], total: int):
    for vals in _readings(group):
        if sum(vals) == total:
            return list(vals)
    return None


def choose(items: list[Item], total: int):
    """Pick the breakdown. Returns (items, values, exact) or None."""
    n = len(items)
    if n < 2:
        return None
    # 1. longest run of consecutive amounts summing to the total
    for length in range(n, 1, -1):
        for i in range(0, n - length + 1):
            vals = _exact(items[i:i + length], total)
            if vals:
                return items[i:i + length], vals, True
    # 2. largest subset summing to the total (prefer labelled amounts)
    if n <= MAX_SUBSET_ITEMS:
        for size in range(n - 1, 1, -1):
            best = None
            for combo in combinations(range(n), size):
                group = [items[k] for k in combo]
                vals = _exact(group, total)
                if vals:
                    labelled = sum(bool(it.label) for it in group)
                    if best is None or labelled > best[0]:
                        best = (labelled, group, vals)
            if best:
                return best[1], best[2], True
    # 3. a labelled breakdown that's close: probably one misread digit
    best = None
    i = 0
    while i < n:
        j = i
        while j < n and items[j].label:
            j += 1
        run = items[i:j]
        if len(run) >= 2 and (best is None or len(run) > len(best)):
            best = run
        i = j + 1
    if best:
        s = sum(it.cents for it in best)
        if abs(s - total) <= NEAR_MISS * total:
            return best, [it.cents for it in best], False
    return None


# --- categories -------------------------------------------------------------

def _norm(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (label or "").lower())).strip()


def _digits_close(a: int, b: int) -> bool:
    """Same amount with a digit or two misread (86.23 vs 86.20)."""
    if a == b:
        return True
    sa, sb = str(a), str(b)
    if abs(len(sa) - len(sb)) > 1:
        return False
    if RAPIDFUZZ_AVAILABLE:
        return fuzz.ratio(sa, sb) >= 70
    return sum(x != y for x, y in zip(sa, sb)) <= 1 and len(sa) == len(sb)


def learned_labels(conn) -> dict[str, dict[str, int]]:
    """{normalised label: {category: times confirmed}} from every entry whose
    splits (2+) were all set by the reviewer. Each note amount is paired with
    the confirmed split of the same (or nearly the same) amount."""
    out: dict[str, dict[str, int]] = {}
    rows = conn.execute(
        "SELECT t.row_uid, t.notes, t.payee FROM transactions t "
        "WHERE (SELECT COUNT(*) FROM splits s WHERE s.row_uid = t.row_uid) >= 2 "
        "AND t.status IN ('approved', 'pushed') "
        "AND NOT EXISTS (SELECT 1 FROM splits s WHERE s.row_uid = t.row_uid "
        "  AND (s.category_src IS NOT 'manual' OR s.category IS NULL))"
    ).fetchall()
    for r in rows:
        splits = [(abs(s["amount_cents"] or 0), s["category"])
                  for s in db.get_splits(conn, r["row_uid"])]
        items = [it for it in read_items(r["notes"]) + read_items(r["payee"]) if it.label]
        free = list(range(len(splits)))
        # exact amount matches first, then near ones
        for exact in (True, False):
            for it in items:
                if getattr(it, "_used", False):
                    continue
                for k in free:
                    amt, cat = splits[k]
                    if (amt == it.cents) if exact else _digits_close(amt, it.cents):
                        key = _norm(it.label)
                        if key:
                            out.setdefault(key, {}).setdefault(cat, 0)
                            out[key][cat] += 1
                        free.remove(k)
                        it._used = True
                        break
    return out


def _category_choices(conn) -> dict:
    """{active category name -> lowercased 'name description'} for matching."""
    rows = conn.execute(
        "SELECT name, description FROM categories WHERE active = 1"
    ).fetchall()
    return {r["name"]: f"{r['name']} {r['description'] or ''}".lower() for r in rows}


def match_category(label: str, choices: dict, learned: dict) -> str | None:
    key = _norm(label)
    if not key:
        return None

    def top(counts):
        cat = max(counts, key=counts.get)
        return cat if cat in choices else None

    # 1. the label is a category's name ("Food", "Charity")
    for name in choices:
        if _norm(name.split(":")[-1]) == key:
            return name
    # 2. learned from confirmed splits: whole label, then its last word, then
    #    a close spelling ("grocery" ~ "grocerys")
    if key in learned:
        hit = top(learned[key])
        if hit:
            return hit
    last = key.split()[-1]
    for k, counts in learned.items():
        if k.split()[-1] == last and len(last) >= 3:
            hit = top(counts)
            if hit:
                return hit
    if RAPIDFUZZ_AVAILABLE and learned:
        k, score = max(((k, fuzz.ratio(key, k)) for k in learned), key=lambda t: t[1])
        if score >= 80:
            hit = top(learned[k])
            if hit:
                return hit

    # 3. close to a category's name or description
    best_name, best_score = None, 0
    for name, text in choices.items():
        score = 90 if re.search(rf"\b{re.escape(key)}\b", text) else 0
        if RAPIDFUZZ_AVAILABLE:
            score = max(score, fuzz.token_set_ratio(key, text))
        if score > best_score:
            best_name, best_score = name, score
    return best_name if best_score >= config.SPLIT_CATEGORY_MATCH else None


# --- public API -----------------------------------------------------------------

def propose(conn, payee: str | None, notes: str | None,
            total_cents: int | None, learned: dict | None = None) -> list[dict] | None:
    """Return a proposed split list (>=2), or None.

    Each split: {amount_cents, category, category_src, notes}. category_src is
    'proposed' when a category was guessed, else None. When the breakdown as
    read doesn't add up to the total, the first split's notes say by how much
    (the review screen won't approve until it does).
    """
    if not total_cents:
        return None
    total = abs(total_cents)
    items = _usable(read_items(notes) + read_items(payee), total)
    picked = choose(items, total)
    if not picked:
        return None
    group, values, exact = picked

    if learned is None:
        learned = learned_labels(conn)
    choices = _category_choices(conn)
    sign = -1 if total_cents < 0 else 1
    splits = []
    for it, val in zip(group, values):
        cat = match_category(it.label, choices, learned)
        splits.append({
            "amount_cents": sign * val,
            "category": cat,
            "category_src": "proposed" if cat else None,
            "notes": None,
        })
    if not exact:
        diff = sum(values) - total
        splits[0]["notes"] = (
            f"breakdown as read adds to {format_cents(sum(values))}, total is "
            f"{format_cents(total)} ({'over' if diff > 0 else 'short'} by "
            f"{format_cents(abs(diff))}): check a digit"
        )
    return splits


def _untouched(splits) -> bool:
    """No split was set by the reviewer."""
    return all(s["category_src"] != "manual" for s in splits)


def run(conn) -> dict:
    """Propose splits for every needs-review entry the reviewer hasn't split or
    categorized by hand. Returns a summary. Proposals show up in the review UI
    for confirmation."""
    learned = learned_labels(conn)
    considered = proposed = unbalanced = 0
    for r in db.transactions_by_status(conn, "needs_review"):
        splits = db.get_splits(conn, r["row_uid"])
        if not _untouched(splits):
            continue
        considered += 1
        prop = propose(conn, r["payee"], r["notes"], r["amount_cents"], learned)
        if not prop or len(prop) < 2:
            continue
        if [s["amount_cents"] for s in splits] == [p["amount_cents"] for p in prop]:
            for s, p in zip(splits, prop):        # same breakdown: keep any notes
                p["notes"] = s["notes"]
        db.replace_splits(conn, r["row_uid"], prop)
        proposed += 1
        if sum(s["amount_cents"] for s in prop) != r["amount_cents"]:
            unbalanced += 1
    conn.commit()
    return {"considered": considered, "proposed": proposed,
            "unbalanced": unbalanced, "learned_labels": len(learned)}
