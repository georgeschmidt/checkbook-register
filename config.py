"""Paths and settings for the register app.

Code and data are kept apart. ROOT is the folder this file lives in (the code,
safe to publish). HOME is the data folder: photos, readings, the database and
any credentials. It is outside the code unless you say otherwise.

Settings come from environment variables, or from a `.env` file next to this
one (see `.env.example`; real environment variables win). None are required.
"""

import os
from pathlib import Path

# --- Project layout -------------------------------------------------------

ROOT = Path(__file__).resolve().parent


def _load_env(path: Path) -> None:
    """KEY=VALUE lines; blank lines and # comments are ignored."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_env(ROOT / ".env")

HOME = Path(os.environ.get("REGISTER_HOME") or Path.home() / "checkbook-register-data")
HOME = HOME.expanduser().resolve()

IMAGES_DIR = HOME / "images"          # user drops register page photos here
INBOX_DIR = HOME / "inbox"            # Claude writes one extraction JSON per page
INBOX_DONE_DIR = INBOX_DIR / "done"   # processed extraction files moved here
INBOX_CAT_DIR = HOME / "inbox-cat"    # categorization escalation files (both ways)
DATA_DIR = HOME / "data"
SECRETS_DIR = HOME / "secrets"        # Google credential, if you use Sheets

DB_PATH = DATA_DIR / "register.db"
CATEGORIES_SEED = DATA_DIR / "categories.txt"   # one "name | description" per line
SA_KEY_PATH = SECRETS_DIR / "sa.json"           # Google credential (service acct OR OAuth client)
OAUTH_TOKEN_PATH = SECRETS_DIR / "authorized_user.json"  # cached OAuth token (auto-created)

ALL_DIRS = [
    IMAGES_DIR,
    INBOX_DIR,
    INBOX_DONE_DIR,
    INBOX_CAT_DIR,
    DATA_DIR,
    SECRETS_DIR,
]

# --- Contract -------------------------------------------------------------

SCHEMA_VERSION = 1                     # bump when the inbox JSON contract changes
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".tif", ".tiff"}

# --- Review UI ------------------------------------------------------------

REVIEW_HOST = os.environ.get("REGISTER_HOST", "127.0.0.1")
REVIEW_PORT = int(os.environ.get("REGISTER_PORT", "8765"))
CROP_PAD_FRAC = 0.06                   # pad each entry crop by 6% of page height

# --- Dashboard ------------------------------------------------------------

DASHBOARD_HOST = os.environ.get("REGISTER_DASH_HOST", REVIEW_HOST)
DASHBOARD_PORT = int(os.environ.get("REGISTER_DASH_PORT", "8770"))
# Set REGISTER_DASH_NO_BROWSER=1 when running as a background service (no screen).
DASHBOARD_OPEN_BROWSER = not os.environ.get("REGISTER_DASH_NO_BROWSER")

# How the dashboard invokes the locally-installed Claude CLI for the steps that
# need it (extract handwriting, suggest categories). acceptEdits lets Claude
# write the inbox/reply JSON without an interactive prompt.
CLAUDE_CMD = os.environ.get("REGISTER_CLAUDE_CMD", "claude")
CLAUDE_PERMISSION_MODE = os.environ.get("REGISTER_CLAUDE_PERMISSION_MODE", "acceptEdits")
# Caps how long Claude reasons per step (low | medium | high | xhigh | max).
# Uncapped, extraction spent ~70k output tokens and ~20 min per page.
CLAUDE_EFFORT = os.environ.get("REGISTER_CLAUDE_EFFORT", "medium")

# --- Categorization thresholds (see plan) ---------------------------------

FUZZY_ACCEPT = 90        # rapidfuzz token_sort_ratio >= this -> auto-accept
FUZZY_SUGGEST = 75       # >= this (but < accept) -> suggest, human confirms
SPLIT_CATEGORY_MATCH = 85  # word-in-description -> category fuzzy match to guess a split's category
EMBED_ACCEPT = 0.80      # cosine similarity >= this -> auto-accept (tier 3)
EMBED_MODEL = os.environ.get("REGISTER_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
ENABLE_EMBEDDINGS = os.environ.get("REGISTER_EMBEDDINGS", "0") == "1"

# Category given to balance adjustments (the register's own arithmetic errors).
# Renaming it on the Categories page is remembered in the database.
ADJUSTMENT_CATEGORY = os.environ.get("REGISTER_ADJUSTMENT_CATEGORY", "Misc")

# --- Google Sheets --------------------------------------------------------

# The long id in the sheet's URL between /d/ and /edit.
SHEET_ID = os.environ.get("REGISTER_SHEET_ID", "")
SHEET_TAB = os.environ.get("REGISTER_SHEET_TAB", "Register")

# Column order written to the sheet (also the header row). One row per split.
# Column A ("row_uid") holds the per-row idempotency key: it equals the entry's
# uid for an unsplit entry and "<entry_uid>.<n>" for each split of a split entry.
# "entry_uid" + "split_index" (trailing) let you group a split entry's rows.
SHEET_COLUMNS = [
    "row_uid",
    "date",
    "check_number",
    "payee",
    "amount",
    "balance",
    "category",
    "group",
    "category_src",
    "balance_ok",
    "source_page",
    "page_sequence",
    "entry_index",
    "notes",
    "entry_uid",
    "split_index",
    "intake_notes",
]


def find_claude() -> str | None:
    """Locate the Claude Code CLI: CLAUDE_CMD on PATH, else the usual install
    places. Claude Code used inside VS Code ships its own claude.exe in the
    extension folder (renamed on every update) without putting it on PATH, so
    the newest such copy is used as a fallback."""
    import glob
    import shutil
    exe = shutil.which(CLAUDE_CMD)
    if exe:
        return exe
    home = Path.home()
    candidates = [home / ".local" / "bin" / "claude.exe",
                  home / ".local" / "bin" / "claude",
                  home / ".claude" / "local" / "claude.exe",
                  home / ".claude" / "local" / "claude"]
    for c in candidates:
        if c.is_file():
            return str(c)
    for ext_dir in (".vscode", ".vscode-insiders", ".cursor"):
        found = glob.glob(str(home / ext_dir / "extensions" / "anthropic.claude-code-*"
                              / "resources" / "native-binary" / "claude*"))
        found = [f for f in found if Path(f).is_file()]
        if found:
            return max(found, key=lambda f: Path(f).stat().st_mtime)
    return None


def ensure_dirs() -> None:
    """Create every working directory if missing. Safe to call repeatedly."""
    for d in ALL_DIRS:
        d.mkdir(parents=True, exist_ok=True)
