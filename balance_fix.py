"""Likely fixes for an entry whose running balance doesn't match (Amounts step).

The balance is what is written on the paper, so nothing here ever changes it:
where it looks misread, the reviewer is told what to look for and types it.

Returned best guess first; the reviewer picks one after looking at the photo:
  restore     the amount as first read reconciles; a later edit broke it
  previous    the entry above is off too: fix that one first
  note        something to check on the photo: a balance that looks misread,
              or a page that may be missing
  amount      one digit (or the sign) of the amount away from matching
  adjustment  the amounts are right and the register's arithmetic is wrong;
              not offered where a page seems to be missing
"""

from money import format_cents


def _money(c: int) -> str:
    return f"{c / 100:,.2f}"


def _note(why: str) -> dict:
    return {"kind": "note", "label": "", "why": why}


def _one_digit_apart(a: int, b: int) -> bool:
    """One digit changed, added or dropped, or two neighbours swapped."""
    a, b = str(abs(a)), str(abs(b))
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1
                               and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    if len(a) < len(b):
        a, b = b, a
    return len(a) == len(b) + 1 and any(a[:i] + a[i + 1:] == b for i in range(len(a)))


def fixes(links: dict, uid: str, amount_confidence: str | None = None) -> list[dict]:
    here = links[uid]
    r, diff = here["row"], here["diff"]
    if here["start"]:
        return []
    if diff is None:
        if r["balance_cents"] is None and here["expected"] is not None:
            return [_note("The balance couldn't be read. The amounts lead to "
                          f"{_money(here['expected'])}; type what the photo shows.")]
        return []
    if diff == 0:
        return []
    out = []

    ra, rb = r["read_amount_cents"], r["read_balance_cents"]
    if ra is not None and rb is not None and here["prev_balance"] + ra == rb \
            and (ra, rb) != (r["amount_cents"], r["balance_cents"]):
        if rb == r["balance_cents"]:
            out.append({"kind": "restore", "amount": format_cents(ra),
                        "amount_kind": "debit" if ra < 0 else "credit", "adjustment": "",
                        "label": f"Go back to {_money(ra)}",
                        "why": "That's how it was first read, and it matches. "
                               "A later edit changed it."})
        else:
            out.append(_note(f"This was first read as {_money(ra)}, balance {_money(rb)}, which "
                             "matches. A later edit changed it. If the photo shows those "
                             "numbers, type them back in."))

    above = links.get(here["prev_uid"])
    if above and above["diff"]:
        pr = above["row"]
        out.append({"kind": "previous", "goto": here["prev_uid"],
                    "label": f"Go to the entry above (p{pr['page_sequence']}.{pr['entry_index']})",
                    "why": "Its balance is off too. Fix that one first; this one may then match."})

    if here["page_break"]:
        out.append(_note(f"A page may be missing before this one: {here['page_break']}. "
                         "Add the missing photo rather than an adjustment."))

    run = misread_run(links, uid)
    if run:
        last = links[run[-1]]["row"]
        which = "this balance was probably misread" if len(run) == 1 else \
            (f"the balances from here to p{last['page_sequence']}.{last['entry_index']} "
             "were probably misread")
        out.append(_note(f"The difference is undone {'right after' if len(run) == 1 else 'later'}, "
                         f"so {which}. Check whether the photo shows "
                         f"{_money(here['expected'])} here. If it does, type it in; "
                         "if not, use an adjustment."))

    need = r["amount_cents"] + diff
    reason = None
    if need and need == -r["amount_cents"]:
        reason = "Money in and money out look swapped."
    elif need and (need < 0) == (r["amount_cents"] < 0) and \
            _one_digit_apart(need, r["amount_cents"]):
        reason = "One digit different from what was read. Check it on the photo."
    amount = reason and {
        "kind": "amount", "amount": format_cents(need),
        "amount_kind": "debit" if need < 0 else "credit",
        "label": f"Change the amount to {_money(need)}", "why": reason}

    adjust = None
    if not here["page_break"] and not (above and above["diff"]):
        total = (r["adjustment_cents"] or 0) + diff
        adjust = {"kind": "adjustment", "adjustment": format_cents(total),
                  "label": f"Add an adjustment of {total / 100:+,.2f}" if total
                           else "Remove the adjustment",
                  "why": "If the amount and balance are read correctly, the register's "
                         "own arithmetic is off here."}

    # An amount read with high confidence was almost never wrong, so an
    # arithmetic slip is the better guess; otherwise suspect the reading.
    pair = [adjust, amount] if amount_confidence == "high" else [amount, adjust]
    return out + [p for p in pair if p]


def misread_run(links: dict, uid: str) -> list[str]:
    """The entries from this one up to where its mismatch is exactly undone
    (within ten entries), else []. Their balances are all off by the same
    amount: usually one misread balance that the next ones were read to fit,
    sometimes a slip that was noticed and corrected in the register."""
    diff, run = links[uid]["diff"], []
    while diff and uid is not None and len(run) < 10:
        run.append(uid)
        uid = links[uid]["next_uid"]
        if uid is not None and links[uid]["diff"]:
            return run if links[uid]["diff"] == -diff else []
        if uid is not None and links[uid]["diff"] is None:
            return []
    return []
