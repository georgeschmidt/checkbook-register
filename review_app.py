"""The Review page's API (mounted on the dashboard app).

Review has two steps (workflow.py). Amounts: check the amount and balance
against the photo until the running balance matches, then lock them.
Categories: confirm the category or splits of the locked amount and approve,
which updates the learned rules and the remaining suggestions.

Endpoints are plain `def` so FastAPI runs them in a threadpool; each opens its
own short-lived SQLite connection (simplest correct approach for sqlite).
"""

import json

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

import balance_check
import balance_fix
import confidence
import config
import cropper
import db
import layout
import learn
import splitprop
import suggest
import workflow
from money import format_cents, parse_cents


class EditPayload(BaseModel):
    date: str | None = None
    check_number: str | None = None
    payee: str | None = None
    amount: str | None = None          # decimal string from the UI
    balance: str | None = None
    amount_kind: str | None = None
    notes: str | None = None
    adjustment: str | None = None


class LockPayload(BaseModel):
    start_ok: bool = False             # reviewer confirmed a starting balance


class SplitItem(BaseModel):
    amount: str | None = None          # signed decimal string from the UI
    category: str | None = None
    notes: str | None = None


class SplitsPayload(BaseModel):
    splits: list[SplitItem]


class LayoutPayload(BaseModel):
    # Fields sent are applied; fields left out stay as they are.
    sections: int | None = None   # null = automatic, 0 = shares above, 1-3
    move: int | None = None       # -1 / +1: shift this entry and those below
    reset_page: bool = False      # clear every move on this entry's page


def _row_to_dict(r, splits, stage, group_map, links) -> dict:
    d = dict(r)
    d["status"] = stage
    d["adjustment"] = format_cents(r["adjustment_cents"]) if r["adjustment_cents"] else ""
    d["amount"] = format_cents(r["amount_cents"])
    d["balance"] = format_cents(r["balance_cents"])
    try:
        d["confidence"] = json.loads(r["confidence"]) if r["confidence"] else None
    except (TypeError, json.JSONDecodeError):
        d["confidence"] = None
    score = confidence.load(r)
    d["score"] = {"level": score.get("level"), "why": confidence.why(score)} if score else None
    del d["suggestion"]

    here = links.get(r["row_uid"])             # None for rejected entries
    d["start"] = bool(here and here["start"])
    d["prev_balance"] = format_cents(here["prev_balance"]) if here else ""
    d["fixes"] = []
    if here and stage == "amounts":
        fields = (d["confidence"] or {}).get("fields") or {}
        d["fixes"] = balance_fix.fixes(links, r["row_uid"], fields.get("amount"))
    ra, rb = r["read_amount_cents"], r["read_balance_cents"]
    d["first_amount"] = format_cents(ra) if ra is not None and ra != r["amount_cents"] else ""
    d["first_balance"] = format_cents(rb) if rb is not None and rb != r["balance_cents"] else ""

    d["splits"] = [{
        "split_uid": s["split_uid"],
        "split_index": s["split_index"],
        "amount": format_cents(s["amount_cents"]),
        "amount_cents": s["amount_cents"],
        "category": s["category"],
        "category_src": s["category_src"],
        "group": group_map.get(s["category"] or "", ""),
        "notes": s["notes"],
    } for s in splits]

    d["split_ok"] = workflow.splits_add_up(r, splits)
    return d


def _move_from(conn, row, step: int) -> None:
    """Shift this entry and every entry below it on the page by one section,
    by pinning each at its new first section. Entries that share the section
    above keep sharing (they follow the entry they're written in)."""
    regions = layout.page_regions(conn, row["source_page"])
    if row["row_uid"] not in regions:
        raise HTTPException(400, "this page has no detected sections")
    rows = layout.page_rows(conn, row["source_page"])
    start = next(i for i, r in enumerate(rows) if r["row_uid"] == row["row_uid"])
    pins = {}
    prev_section = None
    for i, r in enumerate(rows):
        reg = regions.get(r["row_uid"])
        if reg is None:
            continue
        shares = prev_section is not None and reg["section"] == prev_section
        prev_section = reg["section"]
        if i < start or (shares and i > start):
            continue
        target = reg["section"] + step
        if not 0 <= target < reg["section_count"]:
            raise HTTPException(400, "can't move: an entry would go past the "
                                     + ("top" if step < 0 else "bottom") + " of the page")
        pins[r["row_uid"]] = target
    for uid, target in pins.items():
        db.update_transaction(conn, uid, section_pin=target)
    if row["sections"] == 0:
        db.update_transaction(conn, row["row_uid"], sections=None)


router = APIRouter()


def _relearn(conn) -> None:
    """After an entry becomes approved, or stops being so."""
    learn.rebuild_rules(conn)
    suggest.refresh(conn)


def _need(conn, row_uid: str):
    row = db.get_transaction(conn, row_uid)
    if row is None:
        raise HTTPException(404, "unknown row")
    return row


@router.get("/api/entries")
def list_entries(status: str = "amounts"):
    conn = db.connect()
    try:
        group_map = db.category_group_map(conn)
        links = balance_check.chain(conn)
        return [_row_to_dict(r, sp, st, group_map, links)
                for r, sp, st in workflow.staged(conn) if status in ("all", st)]
    finally:
        conn.close()


@router.get("/api/category-names")
def list_categories():
    conn = db.connect()
    try:
        return db.active_categories(conn)
    finally:
        conn.close()

@router.get("/api/groups")
def list_groups():
    """category name -> group, so the UI can show each split's group."""
    conn = db.connect()
    try:
        return db.category_group_map(conn)
    finally:
        conn.close()

@router.get("/api/crop/{row_uid}")
def crop(row_uid: str):
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        region = layout.entry_region(conn, row) if row is not None else None
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "unknown row")
    png = None
    if region:
        png = cropper.region_crop_png(row["source_page"], region)
    if png is None:
        box = json.loads(row["crop_box"]) if row["crop_box"] else None
        png = cropper.crop_png(row["source_page"], box) if box else None
    if png is None:
        raise HTTPException(404, "no crop available")
    return Response(content=png, media_type="image/png")

@router.get("/api/page/{row_uid}")
def page(row_uid: str):
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "unknown row")
    png = cropper.full_png(row["source_page"])
    if png is None:
        raise HTTPException(404, "no page image available")
    return Response(content=png, media_type="image/png")

@router.get("/api/marked/{row_uid}")
def marked(row_uid: str):
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        region = layout.entry_region(conn, row) if row is not None else None
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "unknown row")
    png = cropper.region_marked_png(row["source_page"], region) if region else None
    if png is None:
        box = json.loads(row["crop_box"]) if row["crop_box"] else None
        png = cropper.marked_png(row["source_page"], box)
    if png is None:
        raise HTTPException(404, "no page image available")
    return Response(content=png, media_type="image/png")

@router.get("/api/entries/{row_uid}/suggest-splits")
def suggest_splits(row_uid: str):
    """A split breakdown read from the entry's notes (not saved)."""
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        if row is None:
            raise HTTPException(404, "unknown row")
        prop = splitprop.propose(conn, row["payee"], row["notes"], row["amount_cents"])
        return {"splits": [{"amount": format_cents(s["amount_cents"]),
                            "category": s["category"] or "",
                            "notes": s["notes"] or ""} for s in prop or []]}
    finally:
        conn.close()

@router.get("/api/layout/{row_uid}")
def get_layout(row_uid: str):
    """Where the entry sits on its page: first section, span, settings.
    null when the page couldn't be laid out (the crop_box is used)."""
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        if row is None:
            raise HTTPException(404, "unknown row")
        return {"region": layout.public(layout.entry_region(conn, row))}
    finally:
        conn.close()

@router.post("/api/entries/{row_uid}/layout")
def set_layout(row_uid: str, payload: LayoutPayload):
    """Change how many sections an entry uses or move it up/down a section.
    Moving pins the entry; the entries below it follow automatically."""
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        if row is None:
            raise HTTPException(404, "unknown row")
        data = payload.model_dump(exclude_unset=True)
        page = row["source_page"]
        if data.get("reset_page"):
            conn.execute("UPDATE transactions SET section_pin = NULL "
                         "WHERE source_page = ?", (page,))
        if "sections" in data:
            n = data["sections"]
            if n is not None and n not in (0, 1, 2, 3):
                raise HTTPException(400, "sections must be 0-3 or null")
            db.update_transaction(conn, row_uid, sections=n)
            if n == 0:
                db.update_transaction(conn, row_uid, section_pin=None)
        if data.get("move"):
            _move_from(conn, row, 1 if data["move"] > 0 else -1)
        conn.commit()
        row = db.get_transaction(conn, row_uid)
        return {"region": layout.public(layout.entry_region(conn, row))}
    finally:
        conn.close()

@router.post("/api/entries/{row_uid}/edit")
def edit(row_uid: str, payload: EditPayload):
    """Change an entry's fields. Amount, kind, balance and adjustment only
    change in the Amounts step."""
    conn = db.connect()
    try:
        row = _need(conn, row_uid)
        data = payload.model_dump(exclude_unset=True)
        edits = {f: data[f] for f in ("date", "check_number", "payee", "notes") if f in data}
        money = {}
        kind = data.get("amount_kind", row["amount_kind"])
        if "amount_kind" in data:
            money["amount_kind"] = kind
        if "amount" in data:
            money["amount_cents"] = parse_cents(data["amount"], kind)
            if money["amount_cents"] is not None and kind in ("debit", "credit"):
                size = abs(money["amount_cents"])          # the kind decides the sign
                money["amount_cents"] = -size if kind == "debit" else size
        if "balance" in data:
            money["balance_cents"] = parse_cents(data["balance"])
        if "adjustment" in data:
            text = (data["adjustment"] or "").strip()
            money["adjustment_cents"] = parse_cents(text) or None
            if text and parse_cents(text) is None:
                raise HTTPException(400, "can't read the adjustment")
        money = {k: v for k, v in money.items() if (v or None) != (row[k] or None)
                 or (v is None) != (row[k] is None)}
        if money and workflow.stage_of(conn, row_uid) != "amounts":
            raise HTTPException(409, "the amounts are locked; use Unlock amounts first")
        changed = learn.apply_field_edits(conn, row_uid, {**edits, **money})
        # A changed number can fix or break the running balance here and on
        # every later entry, so re-check the whole register.
        if money:
            balance_check.reconcile(conn)
        if "payee_norm" in changed and row["status"] in ("approved", "pushed"):
            _relearn(conn)
        return {"ok": True, "changed": list(changed.keys())}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/shift-balances")
def shift_balances(row_uid: str):
    """Apply the 'balances' fix: correct a run of balances misread by the same
    amount. The entries in between still reconcile with each other."""
    conn = db.connect()
    try:
        _need(conn, row_uid)
        links = balance_check.chain(conn)
        run = balance_fix.misread_run(links, row_uid) if row_uid in links else []
        if not run:
            raise HTTPException(409, "these balances no longer follow that pattern")
        diff = links[row_uid]["diff"]
        for uid in run:
            learn.apply_field_edits(
                conn, uid, {"balance_cents": links[uid]["row"]["balance_cents"] - diff})
        balance_check.reconcile(conn)
        return {"ok": True, "changed": len(run)}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/lock")
def lock(row_uid: str, payload: LockPayload):
    """Finish the Amounts step: only when the running balance matches."""
    conn = db.connect()
    try:
        row = _need(conn, row_uid)
        if row["status"] == "rejected":
            raise HTTPException(400, "reopen this entry first")
        if row["amount_cents"] is None or row["balance_cents"] is None:
            raise HTTPException(400, "fill in the amount and the balance first")
        here = balance_check.chain(conn)[row_uid]
        if here["start"]:
            if not payload.start_ok:
                raise HTTPException(400, "confirm the starting balance first")
        elif here["diff"]:
            raise HTTPException(400, "the balance doesn't match yet: off by "
                                     f"{format_cents(here['diff'])}")
        db.update_transaction(conn, row_uid, amounts_locked=1)
        conn.commit()
        suggest.refresh(conn)
        return {"ok": True, "stage": workflow.stage_of(conn, row_uid)}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/unlock")
def unlock(row_uid: str):
    """Back to the Amounts step. Categories are kept."""
    conn = db.connect()
    try:
        was = _need(conn, row_uid)["status"]
        db.update_transaction(conn, row_uid, amounts_locked=0, status="needs_review")
        conn.commit()
        if was != "needs_review":
            balance_check.reconcile(conn)      # a rejected entry rejoins the chain
            _relearn(conn)
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/approve")
def approve(row_uid: str):
    conn = db.connect()
    try:
        row = _need(conn, row_uid)
        if workflow.stage_of(conn, row_uid) not in ("categories", "approved"):
            raise HTTPException(409, "finish the Amounts step first")
        splits = db.get_splits(conn, row_uid)
        if any(s["amount_cents"] is None for s in splits):
            raise HTTPException(400, "every split needs a readable amount")
        if not splits or any(not s["category"] for s in splits):
            raise HTTPException(400, "every split needs a category before approval")
        if not workflow.splits_add_up(row, splits):
            raise HTTPException(400, "can't approve yet: the splits don't add up to the amount")
        db.update_transaction(conn, row_uid, status="approved")
        conn.execute("UPDATE splits SET category_src = 'manual' WHERE row_uid = ?", (row_uid,))
        conn.commit()
        _relearn(conn)
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/reject")
def reject(row_uid: str):
    return _set_status(row_uid, "rejected")


@router.post("/api/entries/{row_uid}/reopen")
def reopen(row_uid: str):
    """Send an approved/rejected row back to review."""
    return _set_status(row_uid, "needs_review")


def _set_status(row_uid: str, status: str) -> dict:
    conn = db.connect()
    try:
        _need(conn, row_uid)
        db.update_transaction(conn, row_uid, status=status)
        conn.commit()
        balance_check.reconcile(conn)          # rejected entries leave the balance chain
        _relearn(conn)
        return {"ok": True}
    finally:
        conn.close()


@router.delete("/api/entries/{row_uid}")
def delete(row_uid: str):
    """Remove a transaction entirely (e.g. a spurious/blank row)."""
    conn = db.connect()
    try:
        if not db.delete_transaction(conn, row_uid):
            raise HTTPException(404, "unknown row")
        conn.commit()
        balance_check.reconcile(conn)
        _relearn(conn)
        return {"ok": True}
    finally:
        conn.close()


@router.post("/api/entries/{row_uid}/splits")
def set_splits(row_uid: str, payload: SplitsPayload):
    conn = db.connect()
    try:
        row = db.get_transaction(conn, row_uid)
        if row is None:
            raise HTTPException(404, "unknown row")
        if workflow.stage_of(conn, row_uid) == "amounts":
            raise HTTPException(409, "finish the Amounts step first")
        # Categories already on the entry stay allowed after being retired.
        valid = set(db.active_categories(conn)) | {
            s["category"] for s in db.get_splits(conn, row_uid)}
        parsed = []
        for s in payload.splits:
            cat = (s.category or "").strip()
            if cat and cat not in valid:
                raise HTTPException(400, f"unknown category: {cat}")
            parsed.append({
                "amount_cents": parse_cents(s.amount, row["amount_kind"]),
                "category": cat or None,
                "notes": s.notes,
            })
        try:
            learn.apply_splits(conn, row_uid, parsed, require_sum=False)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if row["status"] in ("approved", "pushed"):
            _relearn(conn)
        return {"ok": True}
    finally:
        conn.close()

@router.get("/api/summary")
def summary():
    conn = db.connect()
    try:
        return workflow.counts(conn)
    finally:
        conn.close()


@router.get("/review")
def review_page():
    return FileResponse(str(config.ROOT / "static" / "index.html"))
