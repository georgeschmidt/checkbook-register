"""The Claude -> app handoff contract.

Claude (in-session, using vision) writes one JSON file per register page into
inbox/. This module loads and validates those files. We are lenient about
missing optional fields but strict about structure, so a malformed file is
rejected with a clear message rather than silently producing junk rows.
"""

import json
from pathlib import Path

import config

ENTRY_FIELDS = {
    "entry_index", "date", "raw_date", "check_number", "payee",
    "amount", "raw_amount", "balance", "raw_balance", "amount_kind",
    "field_confidence", "crop_box", "notes", "sections",
}
SECTIONS = {0, 1, 2, 3}   # ruled sections an entry uses (0 = inside the one above)
CONFIDENCE = {"high", "medium", "low"}
AMOUNT_KINDS = {"debit", "credit", "unknown"}


class SchemaError(ValueError):
    """Raised when an inbox JSON file does not satisfy the contract."""


def load_page(path: Path) -> dict:
    """Load and validate one inbox JSON file. Raises SchemaError on problems."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SchemaError(f"{path.name}: invalid JSON ({e})") from e
    except OSError as e:
        raise SchemaError(f"{path.name}: cannot read ({e})") from e

    validate_page(data, path.name)
    return data


def validate_page(data: dict, label: str = "<page>") -> None:
    if not isinstance(data, dict):
        raise SchemaError(f"{label}: top level must be an object")

    version = data.get("schema_version")
    if version != config.SCHEMA_VERSION:
        raise SchemaError(
            f"{label}: schema_version {version!r} != expected "
            f"{config.SCHEMA_VERSION}. Update the extract prompt/skill or app."
        )

    if not data.get("source_image"):
        raise SchemaError(f"{label}: missing 'source_image'")

    if not isinstance(data.get("page_sequence"), int):
        raise SchemaError(
            f"{label}: 'page_sequence' must be an integer "
            "(needed for multi-page ordering and the balance carry)."
        )

    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        raise SchemaError(f"{label}: 'entries' must be a non-empty list")

    for i, entry in enumerate(entries):
        _validate_entry(entry, f"{label} entry[{i}]")


def _validate_entry(entry: dict, label: str) -> None:
    if not isinstance(entry, dict):
        raise SchemaError(f"{label}: must be an object")

    if not isinstance(entry.get("entry_index"), int):
        raise SchemaError(f"{label}: 'entry_index' must be an integer")

    unknown = set(entry) - ENTRY_FIELDS
    if unknown:
        raise SchemaError(f"{label}: unknown field(s) {sorted(unknown)}")

    kind = entry.get("amount_kind")
    if kind is not None and kind not in AMOUNT_KINDS:
        raise SchemaError(f"{label}: amount_kind {kind!r} not in {sorted(AMOUNT_KINDS)}")

    box = entry.get("crop_box")
    if box is not None:
        _validate_box(box, label)

    sections = entry.get("sections")
    if sections is not None and (isinstance(sections, bool) or sections not in SECTIONS):
        raise SchemaError(f"{label}: sections must be one of {sorted(SECTIONS)} or null")

    fc = entry.get("field_confidence")
    if fc is not None:
        if not isinstance(fc, dict):
            raise SchemaError(f"{label}: 'field_confidence' must be an object")
        bad = {k: v for k, v in fc.items() if v not in CONFIDENCE}
        if bad:
            raise SchemaError(
                f"{label}: field_confidence values must be in {sorted(CONFIDENCE)}; "
                f"got {bad}"
            )


def _validate_box(box: dict, label: str) -> None:
    if not isinstance(box, dict):
        raise SchemaError(f"{label}: crop_box must be an object")
    for k in ("x0", "y0", "x1", "y1"):
        if k not in box:
            raise SchemaError(f"{label}: crop_box missing '{k}'")
        if not isinstance(box[k], (int, float)):
            raise SchemaError(f"{label}: crop_box['{k}'] must be a number")


def clamp_box(box: dict | None, entry_index: int, entry_count: int) -> dict:
    """Return a sane fractional box (0..1). Falls back to an even y-band split.

    Coordinates from vision are approximate; we clamp them and synthesise a band
    when missing so the review UI can always render something.
    """
    if isinstance(box, dict) and all(k in box for k in ("x0", "y0", "x1", "y1")):
        x0 = _clamp01(box["x0"]); y0 = _clamp01(box["y0"])
        x1 = _clamp01(box["x1"]); y1 = _clamp01(box["y1"])
        if x1 > x0 and y1 > y0:
            return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}

    n = max(entry_count, 1)
    band = 1.0 / n
    y0 = _clamp01(entry_index * band)
    y1 = _clamp01((entry_index + 1) * band)
    return {"x0": 0.0, "y0": y0, "x1": 1.0, "y1": y1}


def _clamp01(v: float) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, v))
