"""Ingest inbox/*.json -> validated, deduped, staged transaction rows.

Pipeline per file:
  1. validate against the contract (schema.py)
  2. dedupe at the page level (image bytes + json bytes) unless --reingest
  3. parse money to signed cents, normalise payee, compute row_uid
  4. insert rows with status='needs_review'
  5. move the processed file to inbox/done/
Then a single running-balance pass over the whole table.
"""

import hashlib
import json
import shutil
from pathlib import Path

import config
import dates
import db
import schema
from balance_check import page_problems, reconcile, sequence_gaps
from money import parse_cents
from textnorm import normalize_payee, row_uid


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path) -> str:
    try:
        return _sha256(path.read_bytes())
    except OSError:
        return ""


def ingest_all(conn, reingest: bool = False) -> dict:
    """Process every *.json directly under inbox/. Returns a summary."""
    config.ensure_dirs()
    files = sorted(p for p in config.INBOX_DIR.glob("*.json") if p.is_file())

    summary = {
        "files": 0, "pages_skipped": 0, "rows_added": 0,
        "rows_duplicate": 0, "errors": [],
    }

    for path in files:
        summary["files"] += 1
        try:
            result = _ingest_file(conn, path, reingest)
        except schema.SchemaError as e:
            summary["errors"].append(str(e))
            continue

        if result["skipped"]:
            summary["pages_skipped"] += 1
        summary["rows_added"] += result["added"]
        summary["rows_duplicate"] += result["duplicate"]

        # Move processed file out of the way (even if skipped as duplicate).
        dest = config.INBOX_DONE_DIR / path.name
        config.INBOX_DONE_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))

    conn.commit()

    dates.fill(conn)
    # One reconciliation pass over everything now that new rows are present.
    summary["balance"] = reconcile(conn)
    summary["sequence_gaps"] = sequence_gaps(conn)
    summary["page_problems"] = page_problems(conn)
    return summary


def _ingest_file(conn, path: Path, reingest: bool) -> dict:
    data = schema.load_page(path)
    raw_bytes = path.read_bytes()
    json_sha = _sha256(raw_bytes)

    source_image = data["source_image"]
    img_path = (config.HOME / source_image)
    file_sha = _file_sha(img_path) if img_path.exists() else ""

    source_page = Path(source_image).name
    page_seq = data["page_sequence"]
    entries = data["entries"]

    if not reingest and db.page_seen(conn, file_sha, json_sha):
        return {"skipped": True, "added": 0, "duplicate": 0}

    img_w = data.get("image_width")
    img_h = data.get("image_height")
    page_conf = data.get("page_confidence")

    added = duplicate = 0
    for entry in entries:
        idx = entry["entry_index"]
        date = entry.get("date")
        raw_date = entry.get("raw_date")
        payee = entry.get("payee")
        kind = entry.get("amount_kind")

        amount_cents = parse_cents(entry.get("amount"), kind)
        balance_cents = parse_cents(entry.get("balance"))
        box = schema.clamp_box(entry.get("crop_box"), idx, len(entries))

        uid = row_uid(page_seq, idx, date, amount_cents, payee)
        confidence = {
            "page": page_conf,
            "image_size": [img_w, img_h],
            "fields": entry.get("field_confidence"),
        }

        ok = db.insert_transaction(conn, {
            "row_uid": uid,
            "source_page": source_page,
            "page_sequence": page_seq,
            "entry_index": idx,
            "date": date,
            "raw_date": raw_date,
            "check_number": entry.get("check_number"),
            "payee": payee,
            "payee_norm": normalize_payee(payee),
            "amount_cents": amount_cents,
            "balance_cents": balance_cents,
            "raw_amount": entry.get("raw_amount"),
            "raw_balance": entry.get("raw_balance"),
            "amount_kind": kind,
            "category": None,
            "category_src": None,
            "crop_box": json.dumps(box),
            "confidence": json.dumps(confidence),
            "status": "needs_review",
            "balance_ok": None,
            "intake_notes": entry.get("notes"),
            "sections": entry.get("sections"),
            "read_amount_cents": amount_cents,
            "read_balance_cents": balance_cents,
        })
        if ok:
            added += 1
            # Every entry starts as one uncategorized split covering its total.
            db.insert_default_split(conn, uid, amount_cents)
        else:
            duplicate += 1

    db.upsert_page(conn, source_page, page_seq, file_sha, json_sha, len(entries))
    return {"skipped": False, "added": added, "duplicate": duplicate}
