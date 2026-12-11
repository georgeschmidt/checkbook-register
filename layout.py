"""Where each entry sits on its page photo, for the review UI.

Glue between the database and rulelines.py: for one page it gathers the
entries (in page order, with Claude's crop_box as a hint and the reviewer's
section settings), lays them out on the detected ruled sections, and returns
one region per entry. Regions are cached until the page's entries, their
settings or the image change.

Per-entry settings (transactions columns, both NULL by default):
  sections     how many ruled sections the entry uses: NULL = decide
               automatically, 0 = shares the section above (e.g. a voided
               check noted on another entry's second line), 1, 2 or 3.
  section_pin  the section the entry starts in, set by "move up/down" in the
               review UI; entries below it follow.
If the image or numpy is missing, or the page can't be laid out, callers fall
back to the stored crop_box.
"""

from __future__ import annotations

import functools
import json
import re

import cropper
import rulelines

_MONEY = re.compile(r"\d+\.\d\d")
_BREAKDOWN = re.compile(r"breakdown|multi-line|multi line", re.I)


def is_void(row) -> bool:
    """A $0 (or amount-less) entry that mentions 'void'."""
    text = " ".join(str(row[k] or "") for k in ("payee", "intake_notes", "check_number"))
    return "void" in text.lower() and not row["amount_cents"]


def looks_multi(row) -> bool:
    """Notes hold a long split breakdown, which usually fills a 2nd section."""
    notes = row["intake_notes"] or ""
    return bool(_BREAKDOWN.search(notes)) and len(_MONEY.findall(notes)) >= 4


def _hint(row):
    try:
        box = json.loads(row["crop_box"]) if row["crop_box"] else None
        return (box["y0"] + box["y1"]) / 2 if box else None
    except (TypeError, ValueError, KeyError):
        return None


def page_rows(conn, source_page):
    return conn.execute(
        "SELECT * FROM transactions WHERE source_page = ? ORDER BY entry_index",
        (source_page,),
    ).fetchall()


def page_regions(conn, source_page: str) -> dict:
    """{row_uid: region} for every entry on the page ({} if unavailable).

    A region has x0,y0,x1,y1 (bounding box), top/bottom (polylines following
    the ruled lines), section (first section index), span, plus `sections`
    and `pin` (the stored settings) and `auto` (no setting stored).
    """
    if not rulelines.AVAILABLE:
        return {}
    img = cropper._resolve_image(source_page)
    if img is None:
        return {}
    rows = page_rows(conn, source_page)
    spec = tuple(
        (r["row_uid"], _hint(r), r["sections"], r["section_pin"],
         is_void(r), looks_multi(r))
        for r in rows
    )
    return _regions_cached(str(img), img.stat().st_mtime, spec)


@functools.lru_cache(maxsize=128)
def _regions_cached(img: str, _mtime: float, spec: tuple) -> dict:
    an = rulelines.analyze(img)
    secs = rulelines.sections(an.lines, an.ink)
    if not secs:
        return {}
    entries = [{"entry_index": i, "hint_y": hint, "span": sections,
                "pin": pin, "void": void, "multi": multi}
               for i, (_uid, hint, sections, pin, void, multi) in enumerate(spec)]
    scores = rulelines.section_scores(secs, an)
    placed = rulelines.layout_page(secs, entries, scores)
    if not placed and any(e["pin"] is not None for e in entries):
        # Conflicting moves: ignore them rather than lose the whole page.
        for e in entries:
            e["pin"] = None
        placed = rulelines.layout_page(secs, entries, scores)
    out = {}
    for i, (uid, _hint_y, sections, pin, _v, _m) in enumerate(spec):
        if i not in placed:
            continue
        first, span = placed[i]
        reg = rulelines.region(secs, first, span)
        reg.update(sections=sections, pin=pin, auto=sections is None and pin is None,
                   section_count=len(secs))
        out[uid] = reg
    return out


def entry_region(conn, row) -> dict | None:
    return page_regions(conn, row["source_page"]).get(row["row_uid"])


def public(reg: dict | None) -> dict | None:
    """The region summary the UI needs (no polylines)."""
    if not reg:
        return None
    return {k: reg[k] for k in ("section", "span", "sections", "pin", "auto",
                                "section_count")}
