# Google Sheets (optional, unfinished)

The app once copied approved entries to a Google Sheet. Nothing in the menu uses
this now, but the commands are still here.

> **`push` is out of date.** It was written before balance adjustments and the
> Amounts step. It doesn't send adjustment lines, and doesn't hold back approved
> entries whose balance no longer matches. Update `sheets.py` before relying on it.

1. `pip install -r requirements-google.txt`
2. In Google Cloud, enable the Google Sheets API and create a credential. Save it
   as `secrets/sa.json` in your data folder, never in this repository. Either
   kind works:
   - **OAuth client ID, Desktop app.** Simplest for your own sheet. A browser
     opens once to sign in, and the token is saved beside it.
   - **Service account.** No browser, but share the sheet with the account's
     email address as an editor.
3. Put the sheet's id, the long part of its address between `/d/` and `/edit`, in
   `.env` as `REGISTER_SHEET_ID`. The tab is `Register` unless you set
   `REGISTER_SHEET_TAB`.
4. `python register.py check-sheet` tests access without changing anything.
