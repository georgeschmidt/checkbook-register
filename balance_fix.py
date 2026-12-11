"""Likely fixes for an entry whose running balance doesn't match (Amounts step).

Returned best guess first; the reviewer picks one after looking at the photo:
  restore     the numbers as first read reconcile; a later edit broke them
  previous    the entry above is off too: fix that one first
  balance     the next entry is off by the opposite amount, so this balance
              was misread
  balances    the same, but undone a few entries later: a run of balances is
              off by one amount
  amount      one digit (or the sign) of the amount away from matching
  adjustment  the amounts are right and the register's arithmetic is wrong;
              not offered where a page seems to be missing
"""

from money import format_cents


def _money(c: int) -> str:
    return f"{c / 100:,.2f}"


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
            return [{"kind": "balance", "balance": format_cents(here["expected"]),
                     "label": f"Use {_money(here['expected'])} as the balance",
                     "why": "The balance couldn't be read; this is what the amounts lead to."}]
        return []
    if diff == 0:
        return []
    out = []

    ra, rb = r["read_amount_cents"], r["read_balance_cents"]
    if ra is not None and rb is not None and here["prev_balance"] + ra == rb \
            and (ra, rb) != (r["amount_cents"], r["balance_cents"]):
        out.append({"kind": "restore", "amount": format_cents(ra), "balance": format_cents(rb),
                    "amount_kind": "debit" if ra < 0 else "credit", "adjustment": "",
                    "label": f"Go back to {_money(ra)}, balance {_money(rb)}",
                    "why": "That's how it was first read, and it matches. A later edit changed it."})

    above = links.get(here["prev_uid"])
    if above and above["diff"]:
        pr = above["row"]
        out.append({"kind": "previous", "goto": here["prev_uid"],
                    "label": f"Go to the entry above (p{pr['page_sequence']}.{pr['entry_index']})",
                    "why": "Its balance is off too. Fix that one first; this one may then match."})

    if here["page_break"]:
        out.append({"kind": "note", "label": "",
                    "why": f"A page may be missing before this one: {here['page_break']}. "
                           "Add the missing photo rather than an adjustment."})

    run = misread_run(links, uid)
    if len(run) == 1:
        out.append({"kind": "balance", "balance": format_cents(here["expected"]),
                    "label": f"Change the balance to {_money(here['expected'])}",
                    "why": "The next entry is off by the opposite amount, so this balance "
                           "was probably misread. This fixes both."})

    elif run:
        a, b = r, links[run[-1]]["row"]
        out.append({"kind": "balances",
                    "label": f"Change {len(run)} balances by {-diff / 100:+,.2f} "
                             f"(p{a['page_sequence']}.{a['entry_index']} to "
                             f"p{b['page_sequence']}.{b['entry_index']})",
                    "why": f"These balances are all off by the same amount, and it's undone "
                           f"right after. Check the photo: this one should read "
                           f"{_money(here['expected'])}. If it doesn't, use an adjustment."})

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
