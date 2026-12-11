"""SQLite access layer: schema/migrations plus small CRUD helpers.

The local DB is the single staging area. Rows move through a status machine:
    needs_review -> approved -> pushed   (+ terminal 'rejected')
workflow.py splits needs_review into the Totals and Categories review steps.

All money is stored as signed INTEGER cents (never float) so the running
balance check is exact.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY,
  row_uid TEXT UNIQUE NOT NULL,
  source_page TEXT, page_sequence INTEGER, entry_index INTEGER,
  date TEXT, raw_date TEXT, check_number TEXT,
  payee TEXT, payee_norm TEXT,
  amount_cents INTEGER, balance_cents INTEGER,
  raw_amount TEXT, raw_balance TEXT, amount_kind TEXT,
  category TEXT, category_src TEXT,
  crop_box TEXT, confidence TEXT,
  status TEXT NOT NULL DEFAULT 'needs_review',
  balance_ok INTEGER,
  intake_notes TEXT,     -- written by the photo reading; never in a report
  created_at TEXT, updated_at TEXT,
  sections INTEGER,      -- ruled sections used: NULL auto, 0 shares above, 1-3
  section_pin INTEGER,   -- reviewer-set first section on the page (NULL auto)
  adjustment_cents INTEGER,     -- the register's own arithmetic error, if any
  amounts_locked INTEGER,       -- 1 once the reviewer locked the total, 0 unlocked it
  read_amount_cents INTEGER, read_balance_cents INTEGER,   -- as first read
  suggestion TEXT        -- JSON: intake confidence + what was suggested
);
CREATE INDEX IF NOT EXISTS ix_tx_status ON transactions(status);
CREATE INDEX IF NOT EXISTS ix_tx_payee  ON transactions(payee_norm);
CREATE INDEX IF NOT EXISTS ix_tx_order  ON transactions(page_sequence, entry_index);

CREATE TABLE IF NOT EXISTS pages (
  source_page TEXT PRIMARY KEY, page_sequence INTEGER,
  file_sha256 TEXT, json_sha256 TEXT, entry_count INTEGER, ingested_at TEXT
);

CREATE TABLE IF NOT EXISTS payee_map (
  payee_norm TEXT PRIMARY KEY, category TEXT NOT NULL,
  hit_count INTEGER DEFAULT 1, source TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS correction_log (
  id INTEGER PRIMARY KEY, row_uid TEXT, field TEXT,
  old_value TEXT, new_value TEXT, corrected_at TEXT
);

CREATE TABLE IF NOT EXISTS categories (
  name TEXT PRIMARY KEY, description TEXT, category_group TEXT, active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS payee_vectors (
  payee_norm TEXT PRIMARY KEY, category TEXT NOT NULL,
  dim INTEGER, vector BLOB, model TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS splits (
  id INTEGER PRIMARY KEY,
  split_uid TEXT UNIQUE NOT NULL,      -- per-sheet-row idempotency key
  row_uid TEXT NOT NULL,               -- FK -> transactions.row_uid
  split_index INTEGER NOT NULL,        -- 0-based within the entry
  amount_cents INTEGER,                -- signed cents; must sum to entry total
  category TEXT,
  category_src TEXT,                   -- exact|fuzzy|embedding|claude|manual|suggest_*
  notes TEXT,                          -- only ever typed by the user
  created_at TEXT, updated_at TEXT,
  UNIQUE(row_uid, split_index),
  FOREIGN KEY(row_uid) REFERENCES transactions(row_uid) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_splits_row ON splits(row_uid);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path = config.DB_PATH) -> sqlite3.Connection:
    """Open the database with sensible pragmas and row access by name."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables if they do not exist and stamp the schema version."""
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(config.SCHEMA_VERSION),),
    )
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Lightweight in-place migrations for existing databases."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(categories)")}
    if "category_group" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN category_group TEXT")
        conn.commit()

    # Where an entry sits on its page (see layout.py).
    tx_cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    for col in ("sections", "section_pin"):
        if col not in tx_cols:
            conn.execute(f"ALTER TABLE transactions ADD COLUMN {col} INTEGER")
    conn.commit()
    if "amounts_locked" not in tx_cols:
        _migrate_two_step_review(conn)
    if "intake_notes" not in tx_cols:
        _migrate_intake_notes(conn)

    # Backfill: every pre-splits transaction becomes one full-amount split, so
    # every entry has >=1 split. Guarded by a meta flag; runs exactly once.
    done = conn.execute(
        "SELECT value FROM meta WHERE key = 'splits_backfilled'"
    ).fetchone()
    if not done:
        ts = now_iso()
        rows = conn.execute(
            "SELECT row_uid, amount_cents, category, category_src FROM transactions"
        ).fetchall()
        for r in rows:
            # Only seed a default split if the entry has none yet.
            has = conn.execute(
                "SELECT 1 FROM splits WHERE row_uid = ? LIMIT 1", (r["row_uid"],)
            ).fetchone()
            if has:
                continue
            conn.execute(
                "INSERT INTO splits(split_uid, row_uid, split_index, amount_cents, "
                "category, category_src, notes, created_at, updated_at) "
                "VALUES(?,?,0,?,?,?,NULL,?,?)",
                (r["row_uid"], r["row_uid"], r["amount_cents"],
                 r["category"], r["category_src"], ts, ts),
            )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('splits_backfilled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (now_iso(),),
        )
        conn.commit()


def _migrate_two_step_review(conn) -> None:
    """Add the two-step review columns. Entries approved before this existed
    count as locked; the ones whose balance doesn't reconcile show up in the
    Totals step anyway (workflow.stage looks at the balance, too)."""
    if conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone():
        backup(conn, "twostep")
    for col, typ in (("adjustment_cents", "INTEGER"), ("read_amount_cents", "INTEGER"),
                     ("read_balance_cents", "INTEGER"), ("suggestion", "TEXT"),
                     ("amounts_locked", "INTEGER")):
        conn.execute(f"ALTER TABLE transactions ADD COLUMN {col} {typ}")
    conn.execute("UPDATE transactions SET amounts_locked = 1 "
                 "WHERE status IN ('approved', 'pushed')")
    # What Claude first read, from the saved page readings.
    from money import parse_cents
    for path in config.INBOX_DONE_DIR.glob("*.json"):
        try:
            page = json.loads(path.read_text(encoding="utf-8"))
            for e in page["entries"]:
                conn.execute(
                    "UPDATE transactions SET read_amount_cents = ?, read_balance_cents = ? "
                    "WHERE source_page = ? AND entry_index = ?",
                    (parse_cents(e.get("amount"), e.get("amount_kind")),
                     parse_cents(e.get("balance")),
                     Path(page["source_image"]).name, e["entry_index"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    conn.commit()


def _migrate_intake_notes(conn) -> None:
    """What the photo reading wrote becomes the entry's intake notes. The notes
    on the splits are the user's, so messages the app put there are removed."""
    if conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone():
        backup(conn, "notes")
    conn.execute("ALTER TABLE transactions RENAME COLUMN notes TO intake_notes")
    conn.execute("UPDATE splits SET notes = NULL "
                 "WHERE notes LIKE 'breakdown as read adds to %: check a digit'")
    conn.commit()


def backup(conn, tag: str) -> Path:
    """Copy the live database to data/register.db.bak-<tag>-<time>."""
    main = Path(conn.execute("PRAGMA database_list").fetchone()["file"])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = main.with_name(f"{main.name}.bak-{tag}-{stamp}")
    dest = sqlite3.connect(path)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return path


# --- transactions ---------------------------------------------------------

def insert_transaction(conn: sqlite3.Connection, row: dict) -> bool:
    """Insert one staged transaction. Returns False if row_uid already exists."""
    cols = (
        "row_uid", "source_page", "page_sequence", "entry_index",
        "date", "raw_date", "check_number", "payee", "payee_norm",
        "amount_cents", "balance_cents", "raw_amount", "raw_balance",
        "amount_kind", "category", "category_src", "crop_box", "confidence",
        "status", "balance_ok", "intake_notes", "created_at", "updated_at",
        "sections", "read_amount_cents", "read_balance_cents",
    )
    ts = now_iso()
    row = {**row, "created_at": ts, "updated_at": ts}
    values = [row.get(c) for c in cols]
    placeholders = ", ".join("?" for _ in cols)
    try:
        conn.execute(
            f"INSERT INTO transactions ({', '.join(cols)}) VALUES ({placeholders})",
            values,
        )
        return True
    except sqlite3.IntegrityError:
        return False  # duplicate row_uid


def get_transaction(conn: sqlite3.Connection, row_uid: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM transactions WHERE row_uid = ?", (row_uid,)
    ).fetchone()


def transactions_by_status(conn: sqlite3.Connection, status: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM transactions WHERE status = ? "
        "ORDER BY page_sequence, entry_index",
        (status,),
    ).fetchall()


def all_transactions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM transactions ORDER BY page_sequence, entry_index"
    ).fetchall()


def update_transaction(conn: sqlite3.Connection, row_uid: str, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(
        f"UPDATE transactions SET {assignments} WHERE row_uid = ?",
        [*fields.values(), row_uid],
    )


def delete_transaction(conn: sqlite3.Connection, row_uid: str) -> bool:
    """Remove a transaction entirely (e.g. a spurious/blank row). True if a row
    was deleted."""
    cur = conn.execute("DELETE FROM transactions WHERE row_uid = ?", (row_uid,))
    return cur.rowcount > 0


def delete_page(conn: sqlite3.Connection, source_page: str) -> int:
    """Remove a page, its transactions and their splits. Returns the number of
    transactions removed. The caller commits."""
    uids = [r["row_uid"] for r in conn.execute(
        "SELECT row_uid FROM transactions WHERE source_page = ?", (source_page,))]
    conn.executemany("DELETE FROM splits WHERE row_uid = ?", [(u,) for u in uids])
    conn.execute("DELETE FROM transactions WHERE source_page = ?", (source_page,))
    conn.execute("DELETE FROM pages WHERE source_page = ?", (source_page,))
    return len(uids)


def adjustment_category(conn) -> str:
    r = conn.execute("SELECT value FROM meta WHERE key = 'adjustment_category'").fetchone()
    return r["value"] if r else config.ADJUSTMENT_CATEGORY


def status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM transactions GROUP BY status"
    ).fetchall()
    return {r["status"]: r["n"] for r in rows}


# --- splits (sub-transactions of an entry) -------------------------------

def split_uid_for(row_uid: str, split_index: int, n_splits: int) -> str:
    """Per-sheet-row id. A single-split entry keeps the entry's own uid (so rows
    already pushed under the old one-row-per-entry scheme are never re-appended);
    multi-split entries suffix the index."""
    return row_uid if n_splits <= 1 else f"{row_uid}.{split_index}"


def get_splits(conn: sqlite3.Connection, row_uid: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM splits WHERE row_uid = ? ORDER BY split_index", (row_uid,)
    ).fetchall()


def splits_by_rows(conn: sqlite3.Connection, row_uids: list[str]
                   ) -> dict[str, list[sqlite3.Row]]:
    """Batch-load splits for many entries -> {row_uid: [split rows]}."""
    out: dict[str, list[sqlite3.Row]] = {u: [] for u in row_uids}
    if not row_uids:
        return out
    marks = ",".join("?" for _ in row_uids)
    rows = conn.execute(
        f"SELECT * FROM splits WHERE row_uid IN ({marks}) "
        "ORDER BY row_uid, split_index", row_uids,
    ).fetchall()
    for r in rows:
        out.setdefault(r["row_uid"], []).append(r)
    return out


def replace_splits(conn: sqlite3.Connection, row_uid: str, splits: list[dict]) -> None:
    """Replace an entry's entire split set (delete-all-then-insert), recomputing
    each split_uid. `splits` is an ordered list of dicts with keys amount_cents,
    category, category_src, notes. Caller commits."""
    conn.execute("DELETE FROM splits WHERE row_uid = ?", (row_uid,))
    ts = now_iso()
    n = len(splits)
    for i, s in enumerate(splits):
        conn.execute(
            "INSERT INTO splits(split_uid, row_uid, split_index, amount_cents, "
            "category, category_src, notes, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (split_uid_for(row_uid, i, n), row_uid, i, s.get("amount_cents"),
             s.get("category"), s.get("category_src"), s.get("notes"), ts, ts),
        )


def insert_default_split(conn: sqlite3.Connection, row_uid: str,
                         amount_cents) -> None:
    """Seed a fresh entry with one uncategorized split covering the full amount."""
    replace_splits(conn, row_uid, [{"amount_cents": amount_cents}])


def set_split_category(conn: sqlite3.Connection, split_uid: str, category: str,
                       category_src: str) -> None:
    conn.execute(
        "UPDATE splits SET category = ?, category_src = ?, updated_at = ? "
        "WHERE split_uid = ?",
        (category, category_src, now_iso(), split_uid),
    )


# --- pages (dedupe + ordering) -------------------------------------------

def page_seen(conn: sqlite3.Connection, file_sha: str, json_sha: str) -> bool:
    """True if this page was already ingested. Only non-empty hashes count, so
    pages with a missing source image (empty file_sha) don't falsely collide."""
    conditions, params = [], []
    if file_sha:
        conditions.append("file_sha256 = ?")
        params.append(file_sha)
    if json_sha:
        conditions.append("json_sha256 = ?")
        params.append(json_sha)
    if not conditions:
        return False
    query = "SELECT 1 FROM pages WHERE " + " OR ".join(conditions) + " LIMIT 1"
    return conn.execute(query, params).fetchone() is not None


def upsert_page(conn: sqlite3.Connection, source_page: str, page_sequence: int,
                file_sha: str, json_sha: str, entry_count: int) -> None:
    conn.execute(
        "INSERT INTO pages(source_page, page_sequence, file_sha256, json_sha256, "
        "entry_count, ingested_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(source_page) DO UPDATE SET "
        "page_sequence=excluded.page_sequence, file_sha256=excluded.file_sha256, "
        "json_sha256=excluded.json_sha256, entry_count=excluded.entry_count, "
        "ingested_at=excluded.ingested_at",
        (source_page, page_sequence, file_sha, json_sha, entry_count, now_iso()),
    )


def page_sequences(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute(
        "SELECT DISTINCT page_sequence FROM pages "
        "WHERE page_sequence IS NOT NULL ORDER BY page_sequence"
    ).fetchall()
    return [r["page_sequence"] for r in rows]


# --- categories -----------------------------------------------------------

def upsert_category(conn: sqlite3.Connection, name: str, description: str = "",
                    group: str = "") -> None:
    """Insert/refresh a category. Sets group to the given value (so the sheet is
    authoritative); preserves an existing description when none is supplied."""
    conn.execute(
        "INSERT INTO categories(name, description, category_group, active) "
        "VALUES(?,?,?,1) "
        "ON CONFLICT(name) DO UPDATE SET "
        "description = CASE WHEN excluded.description='' "
        "             THEN categories.description ELSE excluded.description END, "
        "category_group = excluded.category_group, active = 1",
        (name.strip(), description.strip(), (group or "").strip()),
    )


def active_categories(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM categories WHERE active = 1 ORDER BY name"
    ).fetchall()
    return [r["name"] for r in rows]


def category_group_map(conn: sqlite3.Connection) -> dict[str, str]:
    """Return {category name -> group} for every category (group may be '')."""
    rows = conn.execute("SELECT name, category_group FROM categories").fetchall()
    return {r["name"]: (r["category_group"] or "") for r in rows}


# --- payee_map (learned rules) -------------------------------------------

def get_payee_category(conn: sqlite3.Connection, payee_norm: str) -> str | None:
    r = conn.execute(
        "SELECT category FROM payee_map WHERE payee_norm = ?", (payee_norm,)
    ).fetchone()
    return r["category"] if r else None


def reinforce_payee(conn: sqlite3.Connection, payee_norm: str, category: str,
                    source: str = "learned") -> None:
    """Add or strengthen a learned payee->category rule."""
    conn.execute(
        "INSERT INTO payee_map(payee_norm, category, hit_count, source, updated_at) "
        "VALUES(?,?,1,?,?) "
        "ON CONFLICT(payee_norm) DO UPDATE SET "
        "category=excluded.category, hit_count=payee_map.hit_count+1, "
        "source=excluded.source, updated_at=excluded.updated_at",
        (payee_norm, category, source, now_iso()),
    )


def all_payee_rules(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT payee_norm, category, hit_count FROM payee_map"
    ).fetchall()


# --- correction log -------------------------------------------------------

def log_correction(conn: sqlite3.Connection, row_uid: str, field: str,
                   old_value, new_value) -> None:
    conn.execute(
        "INSERT INTO correction_log(row_uid, field, old_value, new_value, corrected_at) "
        "VALUES(?,?,?,?,?)",
        (row_uid, field, _s(old_value), _s(new_value), now_iso()),
    )


def _s(v) -> str | None:
    if v is None:
        return None
    return v if isinstance(v, str) else json.dumps(v)
