"""Money parsing for handwritten amounts -> signed integer cents.

Handwritten registers are messy: "1,203 55", "54 20", "$54.20", "(54.20)",
"54.20 CR". We parse defensively and return cents as an int, or None when the
value is unreadable/ambiguous. We never guess silently; callers keep the raw
string and surface low confidence in review.

Sign convention used internally:
    debits (money out) are NEGATIVE, credits (money in) are POSITIVE.
"""

import re

_CR_RE = re.compile(r"\b(cr|credit)\b", re.IGNORECASE)
_DR_RE = re.compile(r"\b(dr|debit)\b", re.IGNORECASE)


def parse_cents(raw: str | None, amount_kind: str | None = None) -> int | None:
    """Parse a handwritten money string into signed integer cents.

    amount_kind ('debit'|'credit'|'unknown'|None) sets the sign when the string
    itself carries no explicit sign. Explicit signs in the string win:
      - leading '-' or parentheses -> negative
      - trailing CR / 'credit'     -> positive (money in)
      - trailing DR / 'debit'      -> negative (money out)
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None

    negative = False
    if "(" in s and ")" in s:           # accounting negatives: (54.20)
        negative = True
    if s.lstrip().startswith("-"):
        negative = True

    explicit_sign = negative
    if _CR_RE.search(s):
        negative = False
        explicit_sign = True
    elif _DR_RE.search(s):
        negative = True
        explicit_sign = True

    # Keep only digits and separators; drop currency symbols, letters, parens.
    cleaned = re.sub(r"[^0-9.,\s]", "", s)
    cents = _digits_to_cents(cleaned)
    if cents is None:
        return None

    if not explicit_sign and amount_kind in ("debit", "credit"):
        negative = amount_kind == "debit"

    return -cents if negative else cents


def _digits_to_cents(cleaned: str) -> int | None:
    """Turn a separator-bearing numeric string into a non-negative cent count.

    Rules:
      - The last '.' or ',' followed by exactly 2 digits is the decimal point.
      - A space before the final 2 digits ("54 20") is treated as the decimal.
      - Otherwise (no decimal separator) the value is whole dollars.
    """
    cleaned = cleaned.strip()
    if not cleaned:
        return None

    # Normalise: find a decimal separator that has exactly two trailing digits.
    m = re.search(r"[.,\s](\d{2})\s*$", cleaned)
    if m:
        decimals = m.group(1)
        whole = cleaned[: m.start()]
        whole_digits = re.sub(r"\D", "", whole)
        if whole_digits == "" and decimals == "":
            return None
        whole_digits = whole_digits or "0"
        try:
            return int(whole_digits) * 100 + int(decimals)
        except ValueError:
            return None

    # No 2-digit decimal tail: treat all digits as whole dollars.
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return None
    try:
        return int(digits) * 100
    except ValueError:
        return None


def format_cents(cents: int | None) -> str:
    """Format signed cents as a plain decimal string, e.g. -5420 -> '-54.20'."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    whole, rem = divmod(abs(cents), 100)
    return f"{sign}{whole}.{rem:02d}"
