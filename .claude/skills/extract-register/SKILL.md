---
name: extract-register
description: Read photos of a handwritten checkbook register and emit one structured JSON file per page into inbox/ for the register app. Use when the user asks to extract, transcribe, or read register/checkbook page images.
---

# Extract checkbook register pages

Convert photographs of a paper checkbook register into structured JSON the local
`register` app can ingest. Each transaction is a two-line handwritten entry;
handwriting may overflow into adjacent rows — read each entry holistically.

## Where the files are

`images/` and `inbox/` are in the app's **data folder**, not in this repository.
Print its path with `python -c "import config; print(config.HOME)"`, and treat
every `images/…` and `inbox/…` path below as relative to it.

## Steps

0. Make sure images are horizontal first: the user should run `register prep`
   (it rotates/normalises `images/` to landscape and bakes the orientation in).
   Read the images in whatever orientation they are stored — your `crop_box`
   coordinates must match that stored orientation.
1. List images in `images/` (extensions: jpg, jpeg, png, heic, webp, tif, tiff).
2. Skip any image that already has a matching file in `inbox/` or `inbox/done/`
   (same stem + `.json`) — it was already processed. Filenames don't reflect
   register order and a page may be photographed twice: before extracting,
   follow the "Page order and duplicate photos" section of
   `prompts/extract_register.md` (skip duplicate photos; set `page_sequence`
   so balances carry over from the previous page).
3. **One page at a time**, for each remaining image: view it, transcribe every
   transaction, and immediately write its JSON file into `inbox/`, named after
   the image stem (`images/2024-03_p07.jpg` → `inbox/2024-03_p07.json`). Only
   then open the next image. Never load several images before writing — saving
   each page right away keeps progress if the run is cut off.
4. Report which files you wrote and flag any pages you found hard to read.

## Output contract — `schema_version: 1`

```jsonc
{
  "schema_version": 1,
  "source_image": "images/<file>",       // relative to project root
  "page_sequence": <int>,                 // page order (REQUIRED, integer)
  "image_width": <int>, "image_height": <int>,
  "page_confidence": "high|medium|low",
  "entries": [
    {
      "entry_index": <int>,               // 0-based top→bottom
      "date": "YYYY-MM-DD" | null,         // ISO only if year is certain
      "raw_date": "<verbatim>",
      "check_number": "<string>",          // "", "DC", "ATM", leading zeros ok
      "payee": "<string>",
      "amount": "<signed decimal>",        // debit negative, credit positive
      "raw_amount": "<verbatim>",
      "balance": "<decimal>",
      "raw_balance": "<verbatim>",
      "amount_kind": "debit|credit|unknown",
      "field_confidence": { "date":"high|medium|low", "check_number":"...",
                            "payee":"...", "amount":"...", "balance":"..." },
      "crop_box": { "x0":0.0, "y0":0.0, "x1":1.0, "y1":0.0 },  // fractional 0..1
      "sections": 1,                       // ruled sections used: 1, 2, 3 or 0
      "notes": "<optional>"
    }
  ]
}
```

## Hard rules

- **Never invent a year.** Unknown year → `date: null`, keep `raw_date`.
- **Keep `raw_amount` / `raw_balance` verbatim** (e.g. `"1,203 55"`).
- **Money out is negative, money in is positive.** Unsure → `amount_kind: "unknown"`.
- **Never compute or correct the running balance** — copy what is written; the app
  reconciles it. Read the balance column first, digit by digit, before the amounts,
  and never change it to make the sums work.
- **Crossed-out entries and voided checks are void:** still transcribe them, but
  `amount: "0.00"`, payee + `" - Void"` (just `"Void"` if none), `notes` starting
  `"VOID: "` with the reason and the amount read through the line. Keep
  `raw_amount` verbatim; copy the balance as written.
- `crop_box` is fractional over the page (top-left → bottom-right of the entry's
  two lines). Approximate; boxes may overlap. Reviewer aid only.
- `sections`: ruled sections (white line over shaded line) the entry fills.
  `1` normally; `2`/`3` when it continues into the next section(s) with no new
  date or amount (usually a split breakdown — part of THIS entry, not a new
  one; put the text in `notes`); `0` when it's written inside the previous
  entry's section (e.g. "2044 void" on that entry's second line).
- Mark ambiguous fields `low` confidence. Don't agonize over unclear glyphs:
  give your best single reading, mark it `low`, and move on. View each image
  once; a human verifies every entry in the review UI.
- Emit **strict JSON** (no comments, no trailing commas, only the fields above).

The full reference prompt lives at `prompts/extract_register.md`.
