"""SQLite storage. One file under DATA_DIR; schema versioned with PRAGMA user_version."""
import secrets
import sqlite3
from datetime import date, datetime

from flask import current_app, g

SCHEMA_V1 = """
CREATE TABLE owner (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    relation TEXT,
    budget_cents INTEGER,
    color TEXT,
    notes TEXT,
    archived INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE size_categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE locations (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    notes TEXT
);

CREATE TABLE label_sizes (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    width REAL NOT NULL,
    height REAL NOT NULL,
    unit TEXT NOT NULL CHECK (unit IN ('in', 'mm')),
    is_default INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE boxes (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL UNIQUE,
    season INTEGER NOT NULL,
    location_id INTEGER REFERENCES locations(id) ON DELETE SET NULL,
    description TEXT,
    label_printed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE gifts (
    id INTEGER PRIMARY KEY,
    season INTEGER NOT NULL,
    title TEXT NOT NULL,
    recipient_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    giver_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'ordered',
    size_id INTEGER REFERENCES size_categories(id) ON DELETE SET NULL,
    store TEXT,
    order_number TEXT,
    purchased_on TEXT,
    price_cents INTEGER,
    box_id INTEGER REFERENCES boxes(id) ON DELETE SET NULL,
    location_id INTEGER REFERENCES locations(id) ON DELETE SET NULL,
    tracking_number TEXT,
    product_url TEXT,
    return_by TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX gifts_season ON gifts(season);
CREATE INDEX gifts_box ON gifts(box_id);

CREATE TABLE receipts (
    id INTEGER PRIMARY KEY,
    gift_id INTEGER NOT NULL REFERENCES gifts(id) ON DELETE CASCADE,
    stored_name TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL
);
"""

SCHEMA_V2 = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    person_id INTEGER UNIQUE REFERENCES people(id) ON DELETE SET NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
INSERT INTO users(id, username, password_hash, is_admin, created_at)
    SELECT id, username, password_hash, 1, created_at FROM owner;
DROP TABLE owner;

ALTER TABLE people ADD COLUMN is_group INTEGER NOT NULL DEFAULT 0;

-- Who is in a group giver, e.g. "Mom & Dad" = Luke + Kelly.
CREATE TABLE group_members (
    group_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (group_id, person_id)
);

-- One gift shared with another login on purpose.
CREATE TABLE gift_shares (
    gift_id INTEGER NOT NULL REFERENCES gifts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (gift_id, user_id)
);

ALTER TABLE gifts ADD COLUMN created_by INTEGER REFERENCES users(id) ON DELETE SET NULL;
UPDATE gifts SET created_by = (SELECT MIN(id) FROM users);
"""

DEFAULT_SIZES = ["Stocking stuffer", "Small gift", "Medium gift", "Big gift", "Experience / other"]
DEFAULT_LOCATIONS = ["Garage shelf", "Basement", "Closet"]
DEFAULT_LABEL_SIZES = [
    ("3 × 2 in", 3, 2, "in", 1),
    ("2.25 × 1.25 in", 2.25, 1.25, "in", 0),
    ("4 × 6 in (shipping)", 4, 6, "in", 0),
    ("62 × 29 mm", 62, 29, "mm", 0),
]
DEFAULT_SETTINGS = {
    "season": str(date.today().year),
    "base_url": "",
    "box_prefix": "BOX",
    "login_title": "Storage Inventory",
    "currency": "$",
    "label_show_code": "1",
    "label_show_location": "0",
    "label_show_initials": "0",
    "label_extra_text": "",
    "tag_greeting": "Happy Holidays",
}

STATUSES = [
    ("idea", "Idea"),
    ("ordered", "Ordered"),
    ("arrived", "Arrived"),
    ("wrapped", "Wrapped"),
    ("given", "Given"),
]
STATUS_LABELS = dict(STATUSES)
# Ideas are not money spent yet.
SPENT_STATUSES = ("ordered", "arrived", "wrapped", "given")


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"])
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        conn.executescript(SCHEMA_V1)
        conn.executemany("INSERT INTO settings(key, value) VALUES (?, ?)", DEFAULT_SETTINGS.items())
        conn.executemany(
            "INSERT INTO size_categories(name, sort_order) VALUES (?, ?)",
            [(n, i) for i, n in enumerate(DEFAULT_SIZES)],
        )
        conn.executemany("INSERT INTO locations(name) VALUES (?)", [(n,) for n in DEFAULT_LOCATIONS])
        conn.executemany(
            "INSERT INTO label_sizes(name, width, height, unit, is_default) VALUES (?, ?, ?, ?, ?)",
            DEFAULT_LABEL_SIZES,
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    if version < 2:
        # Several logins, each optionally linked to a person; groups like "Mom & Dad";
        # "handled by": which logins see gifts from each giver; who added each gift.
        conn.executescript(SCHEMA_V2)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    if version < 3:
        # A "From" name for the gift tag only ("Your elf"); the giver still counts everywhere else.
        conn.execute("ALTER TABLE gifts ADD COLUMN tag_from TEXT")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    conn.close()


# --- settings -------------------------------------------------------------

def get_settings():
    rows = get_db().execute("SELECT key, value FROM settings").fetchall()
    out = dict(DEFAULT_SETTINGS)
    out.update({r["key"]: r["value"] for r in rows})
    return out


def set_setting(key, value):
    db = get_db()
    db.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    db.commit()


# --- boxes ----------------------------------------------------------------

def create_box(season, location_id=None, description=None):
    db = get_db()
    prefix = (get_settings().get("box_prefix") or "BOX").strip().upper()
    n = db.execute("SELECT COUNT(*) FROM boxes").fetchone()[0] + 1
    while True:
        code = f"{prefix}-{n:03d}"
        if not db.execute("SELECT 1 FROM boxes WHERE code = ?", (code,)).fetchone():
            break
        n += 1
    cur = db.execute(
        "INSERT INTO boxes(code, token, season, location_id, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (code, secrets.token_urlsafe(9), season, location_id, description, now_iso()),
    )
    db.commit()
    return cur.lastrowid


# --- label sizes ----------------------------------------------------------

LABEL_SIZE_LIMITS = {"in": (0.5, 12.0), "mm": (12.0, 300.0)}


def parse_label_size(width, height, unit):
    """(w, h, unit) from form text, or raise ValueError with a message for the user."""
    unit = unit if unit in LABEL_SIZE_LIMITS else "in"
    try:
        w, h = float(str(width).strip()), float(str(height).strip())
    except ValueError:
        raise ValueError("Label width and height must be numbers, like 3 or 2.25.") from None
    lo, hi = LABEL_SIZE_LIMITS[unit]
    if not (lo <= w <= hi and lo <= h <= hi):
        raise ValueError(f"Label width and height must be between {lo:g} and {hi:g} {unit}.")
    return w, h, unit


def add_label_size(width, height, unit, name=""):
    """Insert a label size; returns its id. Raises ValueError (message for the user). Caller commits."""
    w, h, unit = parse_label_size(width, height, unit)
    name = (name or "").strip()[:40] or f"{w:g} × {h:g} {unit}"
    return get_db().execute("INSERT INTO label_sizes(name, width, height, unit) VALUES (?, ?, ?, ?)",
                            (name, w, h, unit)).lastrowid


# --- money ----------------------------------------------------------------

def parse_money(text):
    """'$1,234.50' -> 123450. Blank -> None. Raises ValueError on junk."""
    if text is None:
        return None
    cleaned = str(text).strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    if not cleaned:
        return None
    value = round(float(cleaned) * 100)
    if value < 0:
        raise ValueError("negative amount")
    return value


def format_money(cents, symbol="$"):
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{symbol}{cents // 100:,}.{cents % 100:02d}"
