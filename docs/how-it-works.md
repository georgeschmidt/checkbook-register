# How it works

```
photo ─ straighten ─ Claude reads it ─ load + balance check ─ suggest splits
      and categories ─ [you: Totals] ─ [you: Categories] ─ ledger ─ learn
```

Intake does everything up to your review. Money is stored as whole cents, so
balance checks are exact.

## The data folder

Set with `REGISTER_HOME`; created by `python register.py init`.

| Path | What's in it |
|---|---|
| `images/` | page photos; `originals/` keeps them as they were before straightening |
| `inbox/` | Claude's reading of each page (JSON); `done/` once loaded |
| `inbox-cat/` | questions to Claude about categories, and its answers |
| `data/` | `register.db` (the ledger), its backups, the starter categories, the log |
| `secrets/` | a Google credential, only if you use the Sheets commands |

## Confidence

Each entry gets high, medium or low before you look at it, with the reason. It
is the lower of two parts: whether the balance matches, and how clear the
category is. It follows your corrections, so fixing one entry also updates the
next. It's for information only; everything still needs review. The
Intake page shows, per level, how many approved entries you left exactly as
suggested. The rules are in `confidence.py`.

## Balances and adjustments

When *balance before + amount* isn't the written balance, `balance_fix.py`
offers likely fixes, best guess first:

- the numbers as first read matched, and a later edit broke them
- the entry above is off too, so fix that one first
- this balance, or a run of balances, looks misread, with what to look for
- the amount is one digit or a sign away
- an **adjustment**: the amounts are right and the register's own arithmetic
  isn't

The balance is what's written on the paper, so the app never changes it. Only you
can, by typing what the photo shows.

Check the photo before accepting a fix. A fix is saved as soon as you press it, and
a number you type is saved when you leave the field; every entry is then checked
again. Each entry is compared with the balance *written* before it, so an
adjustment explains the difference on its own entry and changes no other balance.

Adjustments are their own line in the
ledger and CSV, under the category in `REGISTER_ADJUSTMENT_CATEGORY` (`Misc`
unless you change it).

`page_sequence` has to be right, because balances carry from page to page. The
Intake page and `python register.py status` warn about gaps.

## Dates

Registers are usually written without the year, so the app takes it from the
nearest dated entry. You can type `5/11` or `5/11/2026`. An entry whose date can't
be completed, such as "5/?", or any entry when none nearby is dated, waits in
Totals until you fill it in. On a new register, dating one entry dates the rest.

## Splits

One entry can be several things: a $200 store check that is $150 groceries and
$50 household. Splits must add up to the entry before it can be approved.

The app looks for labelled amounts in the entry's intake notes that add up to its
total, ignoring other numbers and trying any alternative reading Claude noted.
If a breakdown is close but doesn't add up, it's filled in anyway and Review
shows how far off it is, so you only fix the digit. **Suggest from intake notes**
in Review does the same for one entry.

## Categories and learning

In order, the app tries:

1. payees you've approved before, exactly and then closely spelled
2. optionally, similar meaning (below)
3. Claude, for the rest

For split rows it uses the label beside each amount: a category's name, then
what that label meant in splits you approved, then a loose match.

Each time you approve, reopen, reject or delete an entry, the payee rules are
rebuilt from all approved entries and the waiting suggestions are refreshed.
Only entries with a single category make payee rules.

**Similar meaning** is off by default. `pip install fastembed` and set
`REGISTER_EMBEDDINGS=1` to turn it on.

## Outlines on the photo

The app finds the printed ruled sections on the photo and places entries on them
in order, following tilted or curved pages. When an outline is wrong, use the
bar above the photo: **Entry uses** (how many sections), **▲ ▼** (move this entry
and those below) and **Reset page**. If no ruled lines are found, it uses
Claude's rougher estimate.

## Command line

```bash
python register.py intake                  # same as Run intake
python register.py rerun IMG_0001.jpg      # same as Re-run chosen pages; doesn't ask first
python register.py export-csv --out register.csv
python register.py status                  # counts, balance mismatches, page problems
python register.py drop-page IMG_0001.jpg  # remove a duplicate or badly read page
python register.py prep --rotate cw        # turn photos; see --help for the modes
python register.py -h                      # everything else
```

To undo a re-run, stop the app and copy
`data/register.db.bak-rerun-<time>` over `data/register.db`. Delete
`register.db-wal` and `register.db-shm` if they are there.
