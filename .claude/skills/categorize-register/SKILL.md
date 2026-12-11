---
name: categorize-register
description: Suggest transaction categories (or a split breakdown) for register entries the app could not auto-categorize. Use when inbox-cat/needs-category.json exists or the user asks to categorize escalated register entries.
---

# Categorize escalated register entries

The local `register` app escalates **entries** it can't confidently categorize to
`inbox-cat/needs-category.json`. Turn each into either one category or a split
breakdown read from its description.

`inbox-cat/` is in the app's **data folder**, not in this repository. Print its
path with `python -c "import config; print(config.HOME)"`.

## Steps

1. Read `inbox-cat/needs-category.json`. It contains:
   - `categories`: the **only** allowed category values.
   - `entries`: each has `row_uid`, `payee`, `payee_norm`, `notes`, `raw_amount`,
     and the signed entry total `amount` / `amount_cents`.
2. For each entry, read its description (`payee` + `notes`) and decide:
   - **Single category** — return one value from `categories`.
   - **Split** — if the description shows the amount is several things (e.g.
     "150 groceries 50 household"), return a `splits` list whose signed `amount`s
     **sum exactly to the entry `amount`**.
3. Write `inbox-cat/needs-category.reply.json`:

```json
{ "results": [
    { "row_uid": "<as given>", "category": "<from categories>" },
    { "row_uid": "<as given>", "splits": [
        { "amount": "-150.00", "category": "Groceries" },
        { "amount": "-50.00",  "category": "Household" } ] }
] }
```

4. Tell the user to run `register apply-cats` to import the suggestions.

## Rules

- Every `category` MUST be in the provided `categories` list (others are rejected).
- Keep each `row_uid` exactly as given so the app can match the entry.
- Split `amount`s must sum to the entry `amount` (keep the sign) or the split is
  rejected. Only split when the description actually indicates one.
- Strict JSON only.

These are suggestions only — the user confirms each in the review UI (single-split
categories train the app's exact-match rules; split breakdowns are re-confirmed
every time). Full prompt: `prompts/categorize.md`.
