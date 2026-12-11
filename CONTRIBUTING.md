# Contributing

Bug reports and pull requests are welcome. **Never include real register data**:
no photos, readings, database, screenshots of your entries, or amounts and
payees copied into code, tests or issues. Make examples up.

## Set up

```bash
python -m venv .venv          # then activate it
pip install -r requirements-dev.txt
python -m pytest
```

The tests use made-up pages and a temporary data folder, and never call Claude
or open your own data.

## Keep the working copy apart from the one you use

If you also use the app for your own register, keep two clones:

- one to **develop in**, with a `.env` pointing `REGISTER_HOME` at a folder of
  test data and `REGISTER_DASH_PORT` at a spare port
- one that is **installed**, pointing at your real data, where you only `git pull`

Changes go from the first to GitHub, and from GitHub to the second. Back up the
data folder before pulling a change that touches `_migrate` in `db.py`.

## Code layout

| File | What it does |
|---|---|
| `register.py` | command line |
| `config.py` | data folder, settings, thresholds |
| `intake.py` | new photos to ready for review; re-running pages; calling Claude |
| `imageprep.py` | straightens photos |
| `schema.py`, `ingest.py` | checks Claude's readings and loads them |
| `balance_check.py`, `balance_fix.py` | running balance, and likely fixes |
| `workflow.py` | which review step an entry is in (worked out, not stored) |
| `suggest.py`, `splitprop.py`, `categorize.py`, `embeddings.py` | suggestions |
| `confidence.py` | the confidence measure and its track record |
| `learn.py` | approved entries to rules |
| `cropper.py`, `rulelines.py`, `layout.py` | finding entries on the photo |
| `dashboard.py`, `review_app.py`, `ledger.py`, `report.py` | the web server and its API |
| `db.py`, `money.py`, `dates.py`, `textnorm.py` | database, cents, dates, text helpers |
| `sheets.py` | Google Sheets (see `docs/google-sheets.md`) |
| `static/` | the pages: plain HTML, CSS and JavaScript, no build step |
| `prompts/` | what Claude is asked; the format it must answer in |
| `.claude/skills/` | the same two jobs, for running by hand in Claude Code |

If you change the reading format, change `schema.py`,
`prompts/extract_register.md` and the `extract-register` skill together.
