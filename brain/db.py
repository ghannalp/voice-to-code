"""SQLite storage: conversations and the job queue."""
import sqlite3
import time

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(
  id TEXT PRIMARY KEY, session_id TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, updated_at REAL,
  project TEXT, task TEXT, status TEXT, branch TEXT, summary TEXT,
  log_path TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS pending(
  conversation_id TEXT PRIMARY KEY, task TEXT, created_at REAL, target TEXT);
"""


def connect():
    conn = sqlite3.connect(str(config.state_dir() / "brain.db"), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    if "target" not in [r[1] for r in conn.execute("PRAGMA table_info(pending)")]:
        conn.execute("ALTER TABLE pending ADD COLUMN target TEXT")  # older databases
    return conn


# --- conversations ---
def get_conversation(conn, cid, now=None):
    """Return (conversation_id, session_id or None); starts a new one if unknown/expired."""
    import secrets
    now = now if now is not None else time.time()
    if cid:
        row = conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if row and now - row["updated_at"] <= config.CONVERSATION_TTL:
            return row["id"], row["session_id"]
    return secrets.token_urlsafe(8), None


def save_conversation(conn, cid, session_id, now=None):
    now = now if now is not None else time.time()
    with conn:
        conn.execute(
            "INSERT INTO conversations(id, session_id, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET session_id=excluded.session_id, updated_at=excluded.updated_at",
            (cid, session_id, now))


# --- jobs ---
def add_job(conn, project, task):
    now = time.time()
    with conn:
        cur = conn.execute(
            "INSERT INTO jobs(created_at, updated_at, project, task, status) VALUES(?,?,?,?,'queued')",
            (now, now, project, task))
    return cur.lastrowid


def get_job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs(conn, limit=20):
    return [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]


def update_job(conn, job_id, **fields):
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def approve_job(conn, job_id):
    """ready -> approved atomically. Returns True if changed."""
    with conn:
        cur = conn.execute(
            "UPDATE jobs SET status='approved', updated_at=? WHERE id=? AND status='ready'",
            (time.time(), job_id))
    return cur.rowcount == 1


def next_job(conn, status):
    row = conn.execute("SELECT * FROM jobs WHERE status=? ORDER BY id LIMIT 1", (status,)).fetchone()
    return dict(row) if row else None


def requeue_running(conn):
    with conn:
        conn.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'", (time.time(),))


# --- system tasks waiting for a spoken "evet" ---
def set_pending(conn, cid, task, now=None, target=config.SYSTEM_PROJECT):
    now = now if now is not None else time.time()
    with conn:
        conn.execute("INSERT OR REPLACE INTO pending(conversation_id, task, created_at, target) VALUES(?,?,?,?)",
                     (cid, task, now, target))


def pop_pending(conn, cid, now=None):
    """Remove and return the conversation's pending task as (target, task), or None (also None if it expired)."""
    if not cid:
        return None
    now = now if now is not None else time.time()
    row = conn.execute("SELECT * FROM pending WHERE conversation_id=?", (cid,)).fetchone()
    if not row:
        return None
    with conn:
        conn.execute("DELETE FROM pending WHERE conversation_id=?", (cid,))
    if now - row["created_at"] > config.PENDING_TTL:
        return None
    return (row["target"] or config.SYSTEM_PROJECT, row["task"])
