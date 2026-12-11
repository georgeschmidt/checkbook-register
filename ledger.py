"""The in-app ledger and category list (replacing the Google Sheet), plus CSV.

Everything reads and writes the local SQLite database:
  - ledger_rows():   one row per split, for the Ledger page grid.
  - set_split():     change one split's category or notes from the grid
                     (amounts are changed in Review, where the splits must
                     add up). An approved single-split entry teaches
                     payee -> category, as in Review.
  - export_csv():    the same columns the Google Sheet receives
                     (config.SHEET_COLUMNS), one row per split.
  - categories() / save_categories(): the Categories page. Renaming a category
                     updates every split and learned rule that uses it;
                     removing one only deactivates it (history keeps it).
"""

from __future__ import annotations

import csv
import io

import config
import confidence
import db
import learn
import suggest
import workflow
from money import format_cents


# --- one output row per split (shared with sheets.py) ------------------------

def row_values(entry, split, group_map: dict | None = None) -> list:
    """One output row for one split of one entry, in config.SHEET_COLUMNS
    order. Entry-level fields (date, payee, running balance…) repeat on each
    split row; the running balance, its check and the intake notes appear on the
    first split only."""
    group_map = group_map or {}
    is_primary = split["split_index"] == 0
    mapping = {
        "row_uid": split["split_uid"],
        "date": entry["date"] or (entry["raw_date"] or ""),
        "check_number": entry["check_number"] or "",
        "payee": entry["payee"] or "",
        "amount": format_cents(split["amount_cents"]),
        "balance": format_cents(entry["balance_cents"]) if is_primary else "",
        "category": split["category"] or "",
        "group": group_map.get(split["category"] or "", ""),
        "category_src": split["category_src"] or "",
        "balance_ok": ("" if not is_primary or entry["balance_ok"] is None
                       else ("ok" if entry["balance_ok"] else "MISMATCH")),
        "source_page": entry["source_page"] or "",
        "page_sequence": entry["page_sequence"],
        "entry_index": entry["entry_index"],
        "notes": split["notes"] or "",
        "entry_uid": entry["row_uid"],
        "split_index": split["split_index"],
        "intake_notes": (entry["intake_notes"] or "") if is_primary else "",
    }
    return [mapping[c] for c in config.SHEET_COLUMNS]


def _entries(conn, status: str | None):
    """[(entry, its splits, its stage)] for a status filter. An approved entry
    whose balance no longer reconciles counts as needing review."""
    want = {None: workflow.STAGES, "": workflow.STAGES, "all": workflow.STAGES,
            "active": ("amounts", "categories", "approved", "pushed"),
            "needs_review": ("amounts", "categories")}.get(status, (status,))
    if not set(want) <= set(workflow.STAGES):
        raise ValueError(f"unknown status: {status}")
    return [t for t in workflow.staged(conn) if t[2] in want]


def adjustment_split(conn, entry, splits) -> list[dict]:
    """The extra output row for an entry's balance adjustment ([] if none)."""
    if not entry["adjustment_cents"]:
        return []
    return [{"split_uid": entry["row_uid"] + ".adj", "split_index": len(splits),
             "amount_cents": entry["adjustment_cents"],
             "category": db.adjustment_category(conn), "category_src": "adjustment",
             "notes": "Balance adjustment"}]


# --- ledger ---------------------------------------------------------------------

def ledger_rows(conn, status: str | None = "active") -> list[dict]:
    groups = db.category_group_map(conn)
    out = []
    for e, sp, stage in _entries(conn, status):
        total = sum(s["amount_cents"] or 0 for s in sp)
        score = confidence.load(e)
        for s in [*sp, *adjustment_split(conn, e, sp)]:
            adj = s["category_src"] == "adjustment"
            first = s["split_index"] == 0
            out.append({
                "split_uid": s["split_uid"],
                "entry_uid": e["row_uid"],
                "where": f"p{e['page_sequence']}.{e['entry_index']}",
                "date": e["date"] or e["raw_date"] or "",
                "check_number": e["check_number"] or "",
                "payee": e["payee"] or "",
                "amount": format_cents(s["amount_cents"]),
                "entry_total": format_cents(e["amount_cents"]) if first else "",
                "balance": format_cents(e["balance_cents"]) if first else "",
                "category": s["category"] or "",
                "group": groups.get(s["category"] or "", ""),
                "status": {"amounts": "check total",
                           "categories": "check category"}.get(stage, stage),
                "confidence": score.get("level", "") if first else "",
                "why": confidence.why(score) if first else "",
                "notes": s["notes"] or "",
                "intake_notes": (e["intake_notes"] or "") if first else "",
                "split": "adj" if adj else
                         f"{s['split_index'] + 1}/{len(sp)}" if len(sp) > 1 else "",
                "balance_ok": e["balance_ok"],
                "splits_ok": total == e["amount_cents"],
            })
    return out


def set_split(conn, split_uid: str, category: str | None = None,
              notes: str | None = None, fields: set | None = None) -> dict:
    """Change one split's category and/or notes (only the names in `fields`)."""
    if split_uid.endswith(".adj"):
        raise ValueError("balance adjustments are changed in Review")
    s = conn.execute("SELECT * FROM splits WHERE split_uid = ?", (split_uid,)).fetchone()
    if s is None:
        raise KeyError("unknown split")
    fields = fields or set()
    if "category" in fields:
        category = (category or "").strip() or None
        if category and category not in set(db.active_categories(conn)):
            raise ValueError(f"unknown category: {category}")
    sets, args = [], []
    if "category" in fields:
        sets += ["category = ?", "category_src = ?"]
        args += [category, "manual" if category else None]
        db.log_correction(conn, s["row_uid"], f"split{s['split_index']}.category",
                          s["category"], category)
    if "notes" in fields:
        notes = (notes or "").strip() or None
        sets.append("notes = ?")
        args.append(notes)
    if sets:
        conn.execute(f"UPDATE splits SET {', '.join(sets)}, updated_at = ? "
                     "WHERE split_uid = ?", [*args, db.now_iso(), split_uid])
    conn.commit()
    # Same learning as Review: approved single-split entries teach payee -> category.
    if "category" in fields and \
            db.get_transaction(conn, s["row_uid"])["status"] in ("approved", "pushed"):
        learn.rebuild_rules(conn)
        suggest.refresh(conn)
    return {"group": db.category_group_map(conn).get(category or "", "")
            if "category" in fields else None}


def export_csv(conn, status: str | None = "approved") -> str:
    """CSV text with config.SHEET_COLUMNS, one row per split."""
    groups = db.category_group_map(conn)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(config.SHEET_COLUMNS)
    for e, sp, _stage in _entries(conn, status):
        for s in [*sp, *adjustment_split(conn, e, sp)]:
            w.writerow(row_values(e, s, groups))
    return buf.getvalue()


# --- categories -------------------------------------------------------------------

def categories(conn) -> list[dict]:
    used = dict(conn.execute(
        "SELECT category, COUNT(*) FROM splits WHERE category IS NOT NULL "
        "GROUP BY category").fetchall())
    rows = conn.execute(
        "SELECT name, category_group, description FROM categories "
        "WHERE active = 1 ORDER BY name").fetchall()
    return [{"name": r["name"], "group": r["category_group"] or "",
             "description": r["description"] or "", "used": used.get(r["name"], 0)}
            for r in rows]


def save_categories(conn, items: list[dict]) -> dict:
    """Make the active category list exactly `items`.

    Each item: {name, group, description, original}. `original` is the name
    the row had when loaded ('' for a new row); a different `name` renames the
    category everywhere it's used. Categories left out are deactivated, not
    deleted, so past splits and learned rules keep their names.
    """
    clean, seen = [], set()
    for it in items:
        name = (it.get("name") or "").strip()
        if not name:
            if (it.get("group") or it.get("description") or "").strip():
                raise ValueError("every category needs a name")
            continue
        if name.lower() in seen:
            raise ValueError(f"'{name}' is listed twice")
        seen.add(name.lower())
        clean.append({"name": name, "group": (it.get("group") or "").strip(),
                      "description": (it.get("description") or "").strip(),
                      "original": (it.get("original") or "").strip()})

    renamed = 0
    for it in clean:
        old, new = it["original"], it["name"]
        if old and old != new:
            for table in ("splits", "transactions", "payee_map", "payee_vectors"):
                conn.execute(f"UPDATE {table} SET category = ? WHERE category = ?", (new, old))
            conn.execute("UPDATE categories SET active = 0 WHERE name = ?", (old,))
            if old == db.adjustment_category(conn):
                conn.execute("INSERT OR REPLACE INTO meta(key, value) "
                             "VALUES('adjustment_category', ?)", (new,))
            renamed += 1

    conn.execute("UPDATE categories SET active = 0")
    for it in clean:
        conn.execute(
            "INSERT INTO categories(name, description, category_group, active) "
            "VALUES(?,?,?,1) ON CONFLICT(name) DO UPDATE SET "
            "description = excluded.description, "
            "category_group = excluded.category_group, active = 1",
            (it["name"], it["description"], it["group"]),
        )
    conn.commit()
    return {"saved": len(clean), "renamed": renamed}


def categories_csv(conn) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["name", "group", "description"])
    for c in categories(conn):
        w.writerow([c["name"], c["group"], c["description"]])
    return buf.getvalue()
