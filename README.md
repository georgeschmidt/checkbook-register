# Checkbook Register

Turn photos of a handwritten paper checkbook register into a clean, categorized
ledger on your own computer.

Claude reads the handwriting. A small local web app checks every running
balance, suggests categories and splits, and lets you review each entry against
its photo. It learns from what you approve.

- **Balances are checked to the cent.** An entry can't be approved until
  *balance before + amount = balance written*. When it doesn't match, the app
  suggests the likely fix: a misread digit, a misread balance, or an adjustment
  for a mistake in the register itself.
- **Suggestions come first.** Splits ("Food 412.35 Misc 86.20 …") and categories
  are filled in before you review, with a high, medium or low confidence.
- **It's yours.** The ledger is a SQLite file in a folder you choose. Export it
  to CSV any time.

It's made for one person on one computer. It was built for US-style registers
with two-line entries on ruled, shaded sections, and is used on Windows. It
should work on macOS and Linux, but hasn't been tested there.

## Privacy

The app and its database stay on your computer. Two things do not:

- **Your register photos are sent to Anthropic**, through your own Claude Code
  account, to be read. So are the saved readings of earlier pages, which Claude
  uses to put pages in order.
- **Entries the app can't categorize itself** are sent the same way: payee,
  notes, amount and your category list.

The web app has no password. It listens only on `127.0.0.1`; don't expose it to
a network.

Photos, readings, the database and credentials live in a **data folder** outside
this repository, so they can't be committed by accident.

## Install

You need [Python 3.12+](https://www.python.org/downloads/), Git, and
[Claude Code](https://claude.com/claude-code), installed and signed in.

Clone this repository (the green **Code** button has its address), then in the
new folder:

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python register.py init
```

```bash
# macOS / Linux
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python register.py init
```

`init` creates the data folder and prints where it is. The default is
`checkbook-register-data` in your home folder. To put it elsewhere, or change
other settings, copy `.env.example` to `.env` and edit it before running `init`.

## Use

```bash
python register.py dashboard      # opens http://127.0.0.1:8770
```

1. **Categories.** Replace the starter list with your own.
2. **Intake.** Put photos of register pages in the data folder's `images/`, or
   take them with **Use webcam**. Then press **Run intake**. Reading takes several
   minutes a page. Fill the picture with one page; sharp photos are read best, and
   a phone usually takes sharper ones than a built-in webcam.
3. **Review, step 1: Totals.** Only entries whose balance doesn't match, or can't
   be checked, or that have no full date, wait here. Check them against the photo.
   Lock each entry once its balance matches.
4. **Review, step 2: Categories.** Totals are locked. Confirm the category or
   splits and approve. Enter does the main action.
5. **Ledger.** Every split as one row. Edit categories and notes in place, or
   download a CSV. Notes are yours and start blank. Intake notes are what Claude
   wrote while reading the photo; they never appear in a report.
6. **Reports.** Pick dates (this year, last year, or your own) and see a summary
   or every transaction, sorted by category. Print it or download a CSV. Only
   approved entries count.

If you correct a number and a later entry stops matching, that entry goes back
to Totals, even if it was approved, and returns by itself once it matches.

**Re-run chosen pages**, on the Intake page, deletes those pages' entries and
loads them again from the saved readings. It is for checking changed code, and
it deletes approved entries too. The database is backed up first.

## Try it without photos

Two made-up pages are in `samples/`. This uses a separate, throwaway data folder:

```powershell
$env:REGISTER_HOME = "$HOME\register-demo"
python register.py init
Copy-Item samples\*.json "$env:REGISTER_HOME\inbox"
python register.py ingest
python register.py dashboard
```

(macOS / Linux: `export REGISTER_HOME=~/register-demo` and
`cp samples/*.json "$REGISTER_HOME/inbox"`.)

You get five entries, one of which has a balance that's off by 6.45. There are
no photos to show beside them. Open a new terminal afterwards to go back to your
own data folder.

## Update

```bash
git pull
pip install -r requirements.txt
```

Then restart the app. Your data folder isn't touched by `git pull`; the app
updates the database itself when it starts.

## Back up

Copy the data folder while the app is stopped. `data/register.db` is the ledger;
`images/` and `inbox/done/` let you see photos and re-run pages.

## More

- [How it works](docs/how-it-works.md): confidence, splits, learning, photo
  outlines, the command line
- [Start with Windows](docs/windows-startup.md)
- [Google Sheets](docs/google-sheets.md): optional, unfinished
- [Contributing](CONTRIBUTING.md): tests, code layout, keeping data private

## License

[MIT](LICENSE). The spreadsheet grid is
[Jspreadsheet CE](static/vendor/jspreadsheet/README.txt), also MIT. This project
isn't affiliated with Anthropic.
