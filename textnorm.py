"""Tiny shared text helpers (payee normalisation + row identity)."""

import hashlib
import re

_PUNCT_RE = re.compile(r"[^a-z0-9 ]+")
_WS_RE = re.compile(r"\s+")


def normalize_payee(payee: str | None) -> str:
    """Lowercase, strip punctuation, collapse whitespace.

    Used as the join key for learned rules and dedupe. "Safeway #1234" and
    "safeway 1234" normalise the same way so a learned rule generalises.
    """
    if not payee:
        return ""
    s = payee.lower()
    s = _PUNCT_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


def row_uid(page_sequence, entry_index, date, amount, payee) -> str:
    """Stable identity for a transaction, used for dedupe + sheet idempotency."""
    basis = "|".join(
        str(x) for x in (page_sequence, entry_index, date, amount, payee)
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
