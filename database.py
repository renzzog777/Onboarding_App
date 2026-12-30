"""
database.py
Lightweight SQLite persistence layer for the onboarding test webapp.
No ORM - plain sqlite3, kept intentionally simple.
"""
import sqlite3
import json
import secrets
import os
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# APP_DB_PATH lets the knowledge base worker process (kb/worker.py) open
# the same database the web app uses (tests point it at a temp file).
DB_PATH = os.environ.get("APP_DB_PATH") or os.path.join(BASE_DIR, "data", "tests.db")

TEST_ORDER = ["mouse", "keyboard", "headset", "webcam", "network"]


def get_conn():
    # Several processes write here (the Gunicorn workers, the knowledge base
    # worker): wait up to 15 s for another writer instead of failing at once
    # with "database is locked".
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_conn()
    # WAL: readers never wait for a writer and a writer never waits for
    # readers. The setting is stored in the database file, so once is enough.
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass  # another worker is switching it at the same moment
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            cim_number TEXT NOT NULL,
            created_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'in_progress',
            overall_result TEXT,
            mouse_result TEXT,
            keyboard_result TEXT,
            headset_result TEXT,
            webcam_result TEXT,
            pdf_path TEXT,
            network_type TEXT,
            client_ip TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS resources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            filename TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            uploaded_at TEXT NOT NULL,
            thumbnail TEXT
        )
        """
    )
    # IT knowledge base documents (IT Workspace chat bot). Kept apart from
    # `resources` so they never appear on the public Tutorials page.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS it_docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            file_type TEXT NOT NULL,          -- 'pdf' | 'md'
            filename TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            sha256 TEXT,
            uploaded_at TEXT NOT NULL
        )
        """
    )
    # Apps Version Control (IT Workspace): apps managed in Jamf, entered by hand, with
    # their versions and a log of every change. The log keeps the app's
    # name so entries survive the app being deleted.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS mac_apps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            bundle_id TEXT NOT NULL DEFAULT '',
            vendor TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            deployment TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mac_apps_name ON mac_apps (name COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS mac_app_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id INTEGER NOT NULL REFERENCES mac_apps (id) ON DELETE CASCADE,
            version TEXT NOT NULL,
            status TEXT NOT NULL,
            release_date TEXT NOT NULL DEFAULT '',
            deployed_date TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mac_app_versions ON mac_app_versions (app_id, version COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS mac_app_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id INTEGER REFERENCES mac_apps (id) ON DELETE SET NULL,
            app_name TEXT NOT NULL,
            ts TEXT NOT NULL,
            message TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mac_app_log_app ON mac_app_log (app_id, ts);
        """
    )
    # IT Workspace user accounts (users.py). The advisors' pages need no login.
    # session_version goes up when a password is reset or an account is
    # disabled, which logs that account out of every open browser.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS it_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            must_change_password INTEGER NOT NULL DEFAULT 1,
            session_version INTEGER NOT NULL DEFAULT 1,
            failed_logins INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT NOT NULL DEFAULT '',
            last_login TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_it_users_username ON it_users (username COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS it_password_resets (
            token TEXT PRIMARY KEY,
            user_id INTEGER,
            session_version INTEGER,
            code_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            tries INTEGER NOT NULL DEFAULT 0,
            verified INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS ready_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            aliases TEXT NOT NULL DEFAULT '',   -- other ways to ask, one per line
            resource_id INTEGER,                -- guide it comes from (may be deleted later)
            guide_sha TEXT,                     -- that guide's PDF when last reviewed
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL DEFAULT ''
        );
        -- Mac Lock Code (automations/lock_codes.py)
        CREATE TABLE IF NOT EXISTS lock_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            week TEXT UNIQUE,                   -- its Monday; NULL when made by hand
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lock_code_emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,           -- the account may be deleted later
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',  -- sending, sent, failed, cancelled
            tries INTEGER NOT NULL DEFAULT 0,
            tried_at TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lock_code_recipients (user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS lock_code_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL,
            send_time TEXT NOT NULL,
            timezone TEXT NOT NULL,
            enabled_at TEXT NOT NULL,
            updated_by TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS it_user_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            actor TEXT NOT NULL,
            username TEXT NOT NULL,
            message TEXT NOT NULL
        );
        """
    )
    # Lightweight migration for databases created before the thumbnail
    # column existed - CREATE TABLE IF NOT EXISTS above won't add it to an
    # already-existing table, so add it here and ignore the error if it's
    # already present.
    for column in ("thumbnail", "sha256"):
        try:
            conn.execute(f"ALTER TABLE resources ADD COLUMN {column} TEXT")
        except sqlite3.OperationalError:
            pass
    # Apps Version Control: when a deployed version stopped being in use (Update history).
    try:
        conn.execute("ALTER TABLE mac_app_versions ADD COLUMN retired_date TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    # Apps Version Control: when the app's icon was last uploaded ('' = no icon); also busts browser caches.
    try:
        conn.execute("ALTER TABLE mac_apps ADD COLUMN icon_at TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    # Apps Version Control: who deployed each version. Before this column the
    # version notes were used for that, so move them over once, when it is added.
    try:
        conn.execute("ALTER TABLE mac_app_versions ADD COLUMN deployed_by TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE mac_app_versions SET deployed_by = substr(trim(notes), 1, 200), notes = '' "
                     "WHERE trim(notes) != ''")
    except sqlite3.OperationalError:
        pass
    # IT Workspace accounts: email address, where temporary passwords are sent.
    try:
        conn.execute("ALTER TABLE it_users ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    # Apps Version Control: the "Retired" status was renamed "Deprecated" (2026-12-04).
    conn.execute("UPDATE mac_app_versions SET status = 'Deprecated' WHERE status = 'Retired'")
    # Same lightweight migration pattern for sessions created before the
    # network_type/client_ip columns existed.
    for column in ("network_type", "client_ip", "network_raw_info", "network_result", "token"):
        try:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} TEXT")
        except sqlite3.OperationalError:
            pass
    # Advisor pages are addressed by a random token, not the row number,
    # so nobody can walk /result/1, /result/2... (added 2026-12-21).
    for (sid,) in conn.execute("SELECT id FROM sessions WHERE token IS NULL").fetchall():
        conn.execute("UPDATE sessions SET token = ? WHERE id = ?", (new_token(), sid))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS sessions_token ON sessions(token)")
    conn.commit()
    conn.close()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_token():
    return secrets.token_urlsafe(18)  # 24 characters, 144 random bits


def create_session(full_name, cim_number, network_type=None, client_ip=None):
    """Returns the new row id; get_session(id)["token"] addresses its pages."""
    conn = get_conn()
    cur = conn.execute(
        """
        INSERT INTO sessions (full_name, cim_number, created_at, status, network_type, client_ip, token)
        VALUES (?, ?, ?, 'in_progress', ?, ?, ?)
        """,
        (full_name, cim_number, _now(), network_type, client_ip, new_token()),
    )
    conn.commit()
    session_id = cur.lastrowid
    conn.close()
    return session_id


def get_session(session_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    conn.close()
    return row


def get_session_by_token(token):
    conn = get_conn()
    row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
    conn.close()
    return row


def save_test_result(session_id, test_type, result_dict):
    if test_type not in TEST_ORDER:
        raise ValueError(f"Unknown test type: {test_type}")
    column = f"{test_type}_result"
    conn = get_conn()
    conn.execute(
        f"UPDATE sessions SET {column} = ? WHERE id = ?",
        (json.dumps(result_dict), session_id),
    )
    conn.commit()
    conn.close()


def finalize_session(session_id, overall_result, pdf_path):
    conn = get_conn()
    conn.execute(
        """
        UPDATE sessions
        SET status = 'completed', completed_at = ?, overall_result = ?, pdf_path = ?
        WHERE id = ?
        """,
        (_now(), overall_result, pdf_path, session_id),
    )
    conn.commit()
    conn.close()


def list_sessions(search=None, limit=200):
    conn = get_conn()
    if search:
        like = f"%{search}%"
        rows = conn.execute(
            """
            SELECT * FROM sessions
            WHERE full_name LIKE ? OR cim_number LIKE ?
            ORDER BY id DESC LIMIT ?
            """,
            (like, like, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    conn.close()
    return rows


def delete_session(session_id):
    conn = get_conn()
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    conn.commit()
    conn.close()


# --- Ready-made answers of the Advisor Assistant (ready_answers.py) ---


def list_ready_answers():
    conn = get_conn()
    rows = conn.execute(
        """
        SELECT a.*, r.title AS guide_title, r.sha256 AS guide_sha_now
        FROM ready_answers a LEFT JOIN resources r ON r.id = a.resource_id
        ORDER BY a.id
        """
    ).fetchall()
    conn.close()
    return rows


def save_ready_answer(answer_id, *, question, answer, aliases, resource_id, guide_sha, enabled, updated_by):
    values = (question, answer, aliases, resource_id, guide_sha, enabled, _now(), updated_by)
    conn = get_conn()
    if answer_id is None:
        conn.execute(
            "INSERT INTO ready_answers (question, answer, aliases, resource_id, guide_sha, enabled, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
    else:
        conn.execute(
            "UPDATE ready_answers SET question = ?, answer = ?, aliases = ?, resource_id = ?, guide_sha = ?, "
            "enabled = ?, updated_at = ?, updated_by = ? WHERE id = ?", values + (answer_id,))
    conn.commit()
    conn.close()


def delete_ready_answer(answer_id):
    conn = get_conn()
    conn.execute("DELETE FROM ready_answers WHERE id = ?", (answer_id,))
    conn.commit()
    conn.close()


# --- Tutorial resources (admin-uploaded PDFs) ---


def add_resource(title, resource_type, filename, original_filename, thumbnail=None, sha256=None):
    conn = get_conn()
    cur = conn.execute(
        """
        INSERT INTO resources (title, resource_type, filename, original_filename, uploaded_at, thumbnail, sha256)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (title, resource_type, filename, original_filename, _now(), thumbnail, sha256),
    )
    conn.commit()
    resource_id = cur.lastrowid
    conn.close()
    return resource_id


def list_resources():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM resources ORDER BY uploaded_at DESC").fetchall()
    conn.close()
    return rows


def get_resource(resource_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM resources WHERE id = ?", (resource_id,)).fetchone()
    conn.close()
    return row


def set_resource_thumbnail(resource_id, thumbnail):
    conn = get_conn()
    conn.execute("UPDATE resources SET thumbnail = ? WHERE id = ?", (thumbnail, resource_id))
    conn.commit()
    conn.close()


def find_resource_by_sha256(sha256):
    conn = get_conn()
    row = conn.execute("SELECT * FROM resources WHERE sha256 = ?", (sha256,)).fetchone()
    conn.close()
    return row


def set_resource_sha256(resource_id, sha256):
    conn = get_conn()
    conn.execute("UPDATE resources SET sha256 = ? WHERE id = ?", (sha256, resource_id))
    conn.commit()
    conn.close()


def replace_resource_file(resource_id, filename, original_filename, sha256, thumbnail, title=None):
    """Point an existing guide at a new PDF (Replace): same id, so its
    download link stays the same."""
    conn = get_conn()
    conn.execute(
        """
        UPDATE resources
        SET filename = ?, original_filename = ?, sha256 = ?, thumbnail = ?,
            uploaded_at = ?, title = COALESCE(?, title)
        WHERE id = ?
        """,
        (filename, original_filename, sha256, thumbnail, _now(), title, resource_id),
    )
    conn.commit()
    conn.close()


def delete_resource(resource_id):
    conn = get_conn()
    conn.execute("DELETE FROM resources WHERE id = ?", (resource_id,))
    conn.commit()
    conn.close()


# --- IT knowledge base documents (PDF or Markdown) ---


def add_it_doc(title, file_type, filename, original_filename, sha256):
    conn = get_conn()
    cur = conn.execute(
        """INSERT INTO it_docs (title, file_type, filename, original_filename, sha256, uploaded_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (title, file_type, filename, original_filename, sha256, _now()),
    )
    conn.commit()
    doc_id = cur.lastrowid
    conn.close()
    return doc_id


def list_it_docs():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM it_docs ORDER BY title COLLATE NOCASE").fetchall()
    conn.close()
    return rows


def get_it_doc(doc_id):
    conn = get_conn()
    row = conn.execute("SELECT * FROM it_docs WHERE id = ?", (doc_id,)).fetchone()
    conn.close()
    return row


def find_it_doc_by_sha256(sha256):
    conn = get_conn()
    row = conn.execute("SELECT * FROM it_docs WHERE sha256 = ?", (sha256,)).fetchone()
    conn.close()
    return row


def delete_it_doc(doc_id):
    conn = get_conn()
    conn.execute("DELETE FROM it_docs WHERE id = ?", (doc_id,))
    conn.commit()
    conn.close()
