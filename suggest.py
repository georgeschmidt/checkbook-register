"""Keep the suggestions on unreviewed entries current: split breakdowns from the
notes, categories from the learned rules, and the confidence score. Runs at
intake and again each time review teaches something. Never touches an approved
entry or a split the reviewer set by hand."""

import categorize
import confidence
import splitprop


def refresh(conn, escalate: bool = False) -> dict:
    """With `escalate`, also write the file of entries that need Claude."""
    splits = splitprop.run(conn)
    cats = categorize.run(conn, escalate=escalate)
    confidence.score_all(conn)
    return {"splits": splits, "categories": cats}
