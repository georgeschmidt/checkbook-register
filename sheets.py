"""Google Sheets output via gspread.

Auth at secrets/sa.json auto-detects the credential type:
  * Service account ({"type": "service_account", ...}) - share the target sheet
    (Editor) with the key's client_email. No browser needed.
  * OAuth desktop/web client ({"installed": {...}} / {"web": {...}}) - opens a
    browser once for consent (using your own Google account, which already owns
    the sheet), then caches a token at secrets/authorized_user.json.

push() is idempotent: it reads the row_uid column already in the sheet and only
appends rows not present, then flips those transactions to status='pushed'.
"""

import json
import sys

import config
import db
from money import format_cents

try:
    import gspread
    from google.oauth2.service_account import Credentials
    GSPREAD_AVAILABLE = True
except Exception:  # pragma: no cover
    gspread = None
    Credentials = None
    GSPREAD_AVAILABLE = False

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]


def _load_credential_info() -> dict:
    if not GSPREAD_AVAILABLE:
        sys.exit("Error: gspread/google-auth not installed. Run: pip install -r requirements-google.txt")
    if not config.SA_KEY_PATH.exists():
        sys.exit(
            f"Error: Google credential not found at {config.SA_KEY_PATH}.\n"
            "Place either a service-account key or an OAuth desktop-client JSON there."
        )
    try:
        return json.loads(config.SA_KEY_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        sys.exit(f"Error: cannot read {config.SA_KEY_PATH}: {e}")


def login(port: int = config.REVIEW_PORT) -> None:
    """Redo the one-time OAuth consent without a browser on this machine.

    Prints a Google sign-in URL to open on any computer; Google then redirects
    to http://localhost:<port>/, which must reach this machine (the SSH tunnel
    already forwards the review port, so that is the default). Replaces the
    cached token, e.g. after Sheets access fails with 'invalid_grant'.
    """
    info = _load_credential_info()
    if "installed" not in info and "web" not in info:
        sys.exit("Error: google-login is only for an OAuth client in secrets/sa.json.")
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(config.SA_KEY_PATH), SCOPES)
    creds = flow.run_local_server(
        host="localhost", bind_addr="127.0.0.1", port=port, open_browser=False,
        authorization_prompt_message="Open this URL in your browser to sign in to Google:\n{url}\n",
        success_message="Signed in. You can close this tab and return to the dashboard.",
    )
    config.OAUTH_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    print(f"Saved new Google sign-in to {config.OAUTH_TOKEN_PATH}")


def _client():
    info = _load_credential_info()

    if info.get("type") == "service_account":
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
        return gspread.authorize(creds)

    if "installed" in info or "web" in info:
        # OAuth client: interactive consent the first run, cached thereafter.
        try:
            return gspread.oauth(
                credentials_filename=str(config.SA_KEY_PATH),
                authorized_user_filename=str(config.OAUTH_TOKEN_PATH),
                scopes=SCOPES,
            )
        except Exception as e:
            sys.exit(
                "Error: OAuth sign-in failed. Run this in your own terminal so a "
                f"browser can open for one-time consent.\nDetails: {e}"
            )

    sys.exit(
        f"Error: {config.SA_KEY_PATH} is not a recognized Google credential.\n"
        "Expected a service-account key ('type': 'service_account') or an OAuth "
        "desktop-client file ('installed'/'web')."
    )


def _service_account_email() -> str:
    info = _load_credential_info()
    if info.get("type") == "service_account":
        return info.get("client_email", "?")
    return "(OAuth user account — share not required; you own the sheet)"


def _open_worksheet(sheet_id: str, tab: str):
    gc = _client()
    try:
        sh = gc.open_by_key(sheet_id)
    except Exception as e:
        if "403" in str(e) or "PERMISSION" in str(e).upper():
            sys.exit(
                f"Error: no access to sheet {sheet_id}.\n"
                f"Share it (Editor) with the service account: {_service_account_email()}"
            )
        sys.exit(f"Error: could not open sheet {sheet_id}: {e}")
    try:
        return sh.worksheet(tab)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab, rows=1000, cols=len(config.SHEET_COLUMNS))
        ws.append_row(config.SHEET_COLUMNS, value_input_option="RAW")
        return ws


def _row_values(entry, split, group_map: dict | None = None) -> list:
    """One sheet row for one split (shared with the CSV export)."""
    import ledger
    return ledger.row_values(entry, split, group_map)


def check(sheet_id: str = "", tab: str = "") -> dict:
    """Read-only access check: confirm the service account can open the sheet.

    Does not write anything. Useful right after setting up credentials.
    """
    sheet_id = sheet_id or config.SHEET_ID
    if not sheet_id:
        sys.exit("Error: no sheet id. Pass --sheet <id> or set REGISTER_SHEET_ID.")
    gc = _client()
    try:
        sh = gc.open_by_key(sheet_id)
    except Exception as e:
        if "403" in str(e) or "PERMISSION" in str(e).upper():
            sys.exit(
                f"Error: no access to sheet {sheet_id}.\n"
                f"Share it (Editor) with the service account: {_service_account_email()}"
            )
        sys.exit(f"Error: could not open sheet {sheet_id}: {e}")
    tabs = [ws.title for ws in sh.worksheets()]
    return {
        "title": sh.title,
        "tabs": tabs,
        "service_account": _service_account_email(),
        "target_tab": tab or config.SHEET_TAB,
    }


def push(conn, sheet_id: str = "", tab: str = "") -> dict:
    """Append approved entries' split rows to the sheet; flip entries to pushed.

    One sheet row per split. An entry is eligible only if it is 'approved', every
    split has a category, and the split amounts sum to the entry total. An entry
    flips to 'pushed' once all of its split rows are present in the sheet.
    """
    sheet_id = sheet_id or config.SHEET_ID
    tab = tab or config.SHEET_TAB
    if not sheet_id:
        sys.exit("Error: no sheet id. Pass --sheet <id> or set REGISTER_SHEET_ID.")

    approved = db.transactions_by_status(conn, "approved")
    splits_map = db.splits_by_rows(conn, [r["row_uid"] for r in approved])

    candidates, uncategorized, mismatched = [], 0, 0
    for r in approved:
        splits = splits_map.get(r["row_uid"], [])
        amts = [s["amount_cents"] for s in splits]
        if not splits or any(s["amount_cents"] is None for s in splits) or \
                (r["amount_cents"] is not None and sum(amts) != r["amount_cents"]):
            mismatched += 1
            continue
        if any(not s["category"] for s in splits):
            uncategorized += 1
            continue
        candidates.append((r, splits))

    if not candidates:
        return {"appended": 0, "skipped_existing": 0,
                "uncategorized": uncategorized, "mismatched": mismatched}

    ws = _open_worksheet(sheet_id, tab)

    # Reconcile the header: extend an older (prefix) header to the current columns
    # rather than writing orphan cells past it.
    header = ws.row_values(1)
    if not header:
        ws.append_row(config.SHEET_COLUMNS, value_input_option="RAW")
    elif header != config.SHEET_COLUMNS and \
            config.SHEET_COLUMNS[:len(header)] == header:
        ws.update([config.SHEET_COLUMNS], "A1", value_input_option="RAW")

    existing = set(ws.col_values(1)[1:])  # split_uids already in the sheet
    group_map = db.category_group_map(conn)  # category -> group

    to_append = []
    pushed_entries = []
    for entry, splits in candidates:
        new_rows = [(_row_values(entry, s, group_map))
                    for s in splits if s["split_uid"] not in existing]
        to_append.extend(new_rows)
        # The entry is fully in the sheet once none of its splits are missing.
        if all(s["split_uid"] in existing for s in splits) or new_rows:
            pushed_entries.append(entry["row_uid"])

    if to_append:
        ws.append_rows(to_append, value_input_option="RAW")
    for uid in pushed_entries:
        db.update_transaction(conn, uid, status="pushed")
    if pushed_entries:
        conn.commit()

    return {
        "appended": len(to_append),
        "skipped_existing": sum(len(s) for _, s in candidates) - len(to_append),
        "uncategorized": uncategorized,
        "mismatched": mismatched,
    }
