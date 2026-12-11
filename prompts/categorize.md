# Categorize unresolved entries → JSON

The local app could not confidently categorize some register **entries** and has
written them to `inbox-cat/needs-category.json`:

```jsonc
{
  "categories": ["Groceries", "Utilities", "..."],   // the ONLY allowed values
  "entries": [
    {
      "row_uid": "a1b2c3d4e5f6a7b8",
      "payee": "Safeway",
      "payee_norm": "safeway",
      "notes": "150 groceries 50 household",   // may hint at a breakdown
      "raw_amount": "200 00",
      "amount": "-200.00",                      // signed entry TOTAL
      "amount_cents": -20000
    }
  ]
}
```

## Task

Read that file. For **each entry**, read its **description** (`payee` + `notes`) and
decide:

- **Single category** — the whole amount is one thing. Return one category from
  the `categories` list.
- **Split** — the description shows the amount is really several things (e.g.
  "150 groceries 50 household"). Return a `splits` list. Each split has its own
  signed `amount` and `category`, and **the split amounts must sum exactly to the
  entry's `amount`** (same sign — money out stays negative).

Write your answer to `inbox-cat/needs-category.reply.json`:

```json
{
  "results": [
    { "row_uid": "a1b2c3d4e5f6a7b8",
      "splits": [
        { "amount": "-150.00", "category": "Groceries" },
        { "amount": "-50.00",  "category": "Household" }
      ] },
    { "row_uid": "b9c8d7e6f5a4b3c2", "category": "Utilities" }
  ]
}
```

## Rules

- Every `category` value **must** be one of the provided `categories` — anything
  else is rejected by the app on import.
- Keep each `row_uid` exactly as given so the app can match the entry.
- For a split, the signed `amount`s **must sum to the entry `amount`** or the whole
  split is rejected. Keep the sign (debits negative, credits positive).
- Only split when the description actually indicates one; otherwise return a single
  `category`.
- If genuinely unsure of a category, use `"Uncategorized"` if present, else the
  closest fit.
- Strict JSON only.

After you write the reply file, the app's Intake imports it by itself (by hand:
`register apply-cats`).
These are **suggestions** — the user still confirms each in the review UI, and that
confirmation is what trains the app's exact-match rules going forward (single-split
entries only; split breakdowns are always re-confirmed).
