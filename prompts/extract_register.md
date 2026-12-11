# Extract a checkbook register page → JSON

You are reading photographs of a **paper checkbook register**. Each transaction
is a **two-line handwritten entry**. Handwriting frequently overflows its ruled
space into the next row — that is expected; read each entry as a whole.

## Task

For **each image** in `images/` that does not already have a matching file in
`inbox/` or `inbox/done/`, produce **one JSON file** in `inbox/` named after the
page (e.g. image `2024-03_p07.jpg` → `inbox/2024-03_p07.json`).

**Work one page at a time:** open one image, transcribe it, write its JSON file,
and only then open the next image. Never load several images before writing.
This run has a time limit, and each page saved right away survives if the run is
cut off; a rerun skips pages that already have a file.

Read carefully and transcribe exactly what is written. Do **not** invent data.

## Page order and duplicate photos

Image filenames do **not** reflect register order, and the same page is
sometimes photographed twice. Before extracting, read the existing page files
(`inbox/*.json` and `inbox/done/*.json`) and note each one's `page_sequence`,
first and last entry dates, and first and last balances. Then, for each image:

- **Duplicate photo:** if its entries are the same as an existing page's
  (same dates, amounts and balances), do **not** write a file. Report it as a
  duplicate of that page.
- **`page_sequence`:** place the page where its first balance continues from
  another page's last balance (last balance + first amount = first balance) and
  its dates follow on. If that slot's number is already taken, or no page
  connects, still choose the best number by date, and say so in your report so
  the user can check for a missing page.

## Output contract (schema_version 1)

```jsonc
{
  "schema_version": 1,
  "source_image": "images/2024-03_p07.jpg",   // path relative to project root
  "page_sequence": 7,                          // INTEGER page order (required)
  "image_width": 4032, "image_height": 3024,   // pixel dimensions if known
  "page_confidence": "high",                   // high | medium | low
  "entries": [
    {
      "entry_index": 0,                        // 0-based, top → bottom
      "date": "2024-03-04",                    // ISO ONLY if the year is certain
      "raw_date": "3/4",                       // verbatim as written
      "check_number": "2041",                  // string; "" / "DC" / "ATM" ok
      "payee": "Safeway",
      "amount": "-54.20",                      // signed; debit negative, credit positive
      "raw_amount": "54 20",                   // verbatim glyphs
      "balance": "1203.55",
      "raw_balance": "1,203 55",               // verbatim glyphs
      "amount_kind": "debit",                  // debit | credit | unknown
      "field_confidence": {                    // high | medium | low per field
        "date": "high", "check_number": "low", "payee": "high",
        "amount": "medium", "balance": "medium"
      },
      "crop_box": { "x0": 0.04, "y0": 0.182, "x1": 0.98, "y1": 0.246 },
      "sections": 1,                           // ruled sections used: 1, 2, 3 or 0
      "notes": "amount digit 2 vs 7 ambiguous"  // optional
    }
  ]
}
```

## Rules (important)

- **Never invent a year.** If the register omits the year, leave `date` null and
  keep `raw_date`. A human confirms the year later.
- **Keep `raw_amount` / `raw_balance` verbatim** (including odd spacing like
  `"54 20"`). Put your best signed numeric reading in `amount` / `balance`.
- **Sign:** money out (checks, withdrawals, debits) is **negative**; deposits and
  credits are **positive**. If unsure, set `amount_kind` to `"unknown"`.
- **Do NOT compute or "fix" the running balance.** Copy the balance exactly as
  written, even if it looks inconsistent — the app checks reconciliation itself.
  The balance is the only independent check on the amounts: a balance worked out
  from a misread amount hides the mistake and makes every later one wrong.
  - Read every balance on the page **first**, digit by digit from the balance
    column alone, before you read the amounts. Never change one afterwards to
    make the sums work.
  - Many registers write the amount again in the balance column, with the new
    balance on the line below it. The balance is the lower number. Use the
    repeated amount to double-check the digits of the amount.
  - If a sum doesn't work, report what is written and mark the doubtful number
    `low`. A mismatch is fine; a made-up balance is not.
- **Crossed-out entries and voided checks are void.** When a whole entry is
  struck through (or written as "void"), still transcribe it, but set `amount`
  to `"0.00"`, add `" - Void"` to the payee (e.g. `"Deposit 101/102 - Void"`;
  just `"Void"` if there is no payee), and start `notes` with `"VOID: "` saying
  why (e.g. "row crossed out, marked 'duplicate'") and the amount you
  read through the line. Keep `raw_amount` verbatim, and copy the balance as
  written.
- **`crop_box`** is fractional (0..1) over the page: `(x0,y0)` top-left,
  `(x1,y1)` bottom-right of the entry's two lines. Approximate is fine; boxes may
  overlap when handwriting overflows. This is only a visual aid for the reviewer.
- **`sections`** — the register is printed in ruled *sections* (a white line
  over a pale-blue shaded line); a normal entry fills one. Set:
  - `1` normally;
  - `2` (or `3`) when the entry continues into the next section(s) with no new
    date or amount there — usually a split breakdown such as
    "Food 412.35 Misc 86.20 …". That continuation is part of this entry,
    **not** a separate entry: put its text in `notes`.
  - `0` when this entry is written *inside* the previous entry's section, e.g.
    "2044 void" squeezed onto that entry's second line.
  Writing often strays over the lines; count the section where the entry's
  date and amount are, not the overflow. The review app uses this to outline
  the entry on the photo.
- **`field_confidence`**: be honest — mark anything ambiguous `low` so the
  reviewer's eye goes there first.
- **Don't agonize over unclear glyphs.** Give your best single reading, mark it
  `low`, note the alternative in `notes` if useful, and move on. Look at each
  image once; don't reopen it to re-check digits. A human verifies every entry
  in the review screen, so speed matters more than resolving every ambiguity.
- Emit **strict JSON only** (no comments in the actual file, no trailing commas).
- Only the fields above are allowed; unknown fields are rejected on ingest.

After writing each file, you're done — the app's Intake loads them by itself.
