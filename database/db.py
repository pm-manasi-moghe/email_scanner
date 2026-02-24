"""
SQLite database layer — emails, drafts, daily_stats, categories tables.
Identical schema to the Gmail scanner; only DATABASE_PATH differs.
"""
import sqlite3
import uuid
import json
from datetime import datetime, date, timedelta
from typing import Optional, List, Dict, Any

import config


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    """Create tables if they don't exist and seed default categories."""
    conn = get_connection()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS emails (
                id              TEXT PRIMARY KEY,
                message_id      TEXT UNIQUE,
                subject         TEXT NOT NULL,
                sender          TEXT NOT NULL,
                recipient       TEXT,
                received_at     TEXT NOT NULL,
                body            TEXT,
                categories      TEXT  DEFAULT '[]',
                ecomm_score     INTEGER DEFAULT 0,
                financial_score INTEGER DEFAULT 0,
                personal_score  INTEGER DEFAULT 0,
                folder          TEXT,
                needs_attention INTEGER DEFAULT 0,
                attention_reason TEXT,
                category_reasoning TEXT,
                processed_at    TEXT,
                raw_headers     TEXT  DEFAULT '{}',
                is_mock         INTEGER DEFAULT 0,
                resolved        INTEGER DEFAULT 0,
                action          TEXT
            );

            CREATE TABLE IF NOT EXISTS drafts (
                id                  TEXT PRIMARY KEY,
                email_id            TEXT NOT NULL REFERENCES emails(id),
                draft_content       TEXT NOT NULL,
                tone                TEXT DEFAULT 'formal',
                key_points          TEXT DEFAULT '[]',
                is_critical         INTEGER DEFAULT 0,
                criticality_reason  TEXT,
                priority            TEXT DEFAULT 'medium',
                status              TEXT DEFAULT 'pending',
                created_at          TEXT NOT NULL,
                updated_at          TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS categories (
                slug               TEXT PRIMARY KEY,
                name               TEXT NOT NULL,
                description        TEXT,
                keywords           TEXT DEFAULT '[]',
                action             TEXT DEFAULT 'auto',
                action_description TEXT,
                color              TEXT DEFAULT '#4361ee',
                is_default         INTEGER DEFAULT 0,
                created_at         TEXT NOT NULL,
                status             TEXT DEFAULT 'approved',
                is_llm_suggested   INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS daily_stats (
                date                    TEXT PRIMARY KEY,
                total_scanned           INTEGER DEFAULT 0,
                ecomm_count             INTEGER DEFAULT 0,
                financial_count         INTEGER DEFAULT 0,
                personal_count          INTEGER DEFAULT 0,
                needs_attention_count   INTEGER DEFAULT 0,
                drafts_pending_count    INTEGER DEFAULT 0,
                computed_at             TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS oauth_tokens (
                username      TEXT PRIMARY KEY,
                provider      TEXT NOT NULL DEFAULT 'microsoft',
                access_token  TEXT NOT NULL,
                refresh_token TEXT,
                expires_at    TEXT NOT NULL,
                scope         TEXT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS last_scan (
                id               INTEGER PRIMARY KEY CHECK (id = 1),
                completed_at     TEXT NOT NULL,
                success         INTEGER NOT NULL,
                emails_processed INTEGER NOT NULL DEFAULT 0,
                error_message   TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                username               TEXT PRIMARY KEY,
                password_hash          TEXT NOT NULL,
                salt                   TEXT NOT NULL,
                role                   TEXT DEFAULT 'user',
                reclassification_access INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS email_feedback (
                id                  TEXT PRIMARY KEY,
                email_id            TEXT,
                subject             TEXT,
                sender              TEXT,
                body_snippet        TEXT,
                original_category   TEXT,
                corrected_category  TEXT,
                created_at          TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS llm_category_suggestions (
                slug      TEXT PRIMARY KEY,
                name      TEXT NOT NULL,
                count     INTEGER DEFAULT 1,
                last_seen TEXT NOT NULL
            );
        """)
        # Seed default categories (INSERT OR IGNORE so re-runs are safe)
        _defaults = [
            ("ecomm",     "Ecommerce", "Online shopping, orders, shipping, and retail emails", "#4361ee", 1),
            ("financial", "Financial", "Emails from banking domains, credit card payments, bills, or loan/EMI related data. Mere mention of money does not qualify — the email must be from a financial institution or directly relate to a financial transaction.", "#2ec4b6", 1),
            ("personal",  "Personal",  "Personal messages, newsletters, and social emails",    "#f77f00", 1),
        ]
        now = datetime.utcnow().isoformat()
        for slug, name, desc, color, is_default in _defaults:
            conn.execute(
                "INSERT OR IGNORE INTO categories "
                "(slug, name, description, color, is_default, created_at, status, is_llm_suggested) "
                "VALUES (?, ?, ?, ?, ?, ?, 'approved', 0)",
                (slug, name, desc, color, is_default, now),
            )
        conn.commit()
        # Migrations: ensure columns exist in older DBs
        cols = [r[1] for r in conn.execute("PRAGMA table_info(emails)").fetchall()]
        if "is_mock" not in cols:
            conn.execute("ALTER TABLE emails ADD COLUMN is_mock INTEGER DEFAULT 0")
            conn.commit()
        if "resolved" not in cols:
            conn.execute("ALTER TABLE emails ADD COLUMN resolved INTEGER DEFAULT 0")
            conn.commit()
        if "action" not in cols:
            conn.execute("ALTER TABLE emails ADD COLUMN action TEXT")
            conn.commit()
        if "graph_id" not in cols:
            conn.execute("ALTER TABLE emails ADD COLUMN graph_id TEXT")
            conn.commit()
        user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "reclassification_access" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN reclassification_access INTEGER DEFAULT 0")
            # Grant access to existing admin users
            conn.execute("UPDATE users SET reclassification_access=1 WHERE role='admin'")
            conn.commit()
        cat_cols = [r[1] for r in conn.execute("PRAGMA table_info(categories)").fetchall()]
        for col, default in [("keywords", "[]"), ("action", "auto"), ("action_description", None), ("sender_patterns", "[]")]:
            if col not in cat_cols:
                clause = f"ALTER TABLE categories ADD COLUMN {col} TEXT"
                if default is not None:
                    clause += f" DEFAULT '{default}'"
                conn.execute(clause)
        if "status" not in cat_cols:
            conn.execute("ALTER TABLE categories ADD COLUMN status TEXT DEFAULT 'approved'")
        if "is_llm_suggested" not in cat_cols:
            conn.execute("ALTER TABLE categories ADD COLUMN is_llm_suggested INTEGER DEFAULT 0")
        conn.commit()
        # Migration: llm_category_suggestions table
        conn.execute(
            "CREATE TABLE IF NOT EXISTS llm_category_suggestions "
            "(slug TEXT PRIMARY KEY, name TEXT NOT NULL, count INTEGER DEFAULT 1, last_seen TEXT NOT NULL)"
        )
        conn.commit()
        # Seed default settings
        _default_settings = {
            "scan_schedule_type": "manual",
            "scan_schedule_time": "08:00",
            "scan_schedule_day":  "monday",
            "report_email":       "",
            "dashboard_url":      "http://localhost:8001",
        }
        now_str = datetime.utcnow().isoformat()
        for k, v in _default_settings.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, now_str),
            )
        conn.commit()
        # Mark any existing mock emails retroactively
        conn.execute("UPDATE emails SET is_mock=1 WHERE message_id LIKE '<mock-%'")
        conn.commit()
        # Seed default users
        _seed_users(conn)
    finally:
        conn.close()


def _seed_users(conn):
    import hashlib, secrets as _secrets
    # (username, password, role, reclassification_access)
    _default_users = [
        ("admin",   "admin123",   "admin", 1),
        ("manasi",  "manasi123",  "user",  0),
        ("privacy", "privacy123", "user",  0),
    ]
    for username, password, role, reclass in _default_users:
        exists = conn.execute(
            "SELECT 1 FROM users WHERE username=?", (username,)
        ).fetchone()
        if not exists:
            salt  = _secrets.token_hex(16)
            phash = hashlib.pbkdf2_hmac(
                "sha256", password.encode(), salt.encode(), 100_000
            ).hex()
            conn.execute(
                "INSERT INTO users (username, password_hash, salt, role, reclassification_access) "
                "VALUES (?,?,?,?,?)",
                (username, phash, salt, role, reclass),
            )
    conn.commit()


# ---------------------------------------------------------------------------
# Category operations
# ---------------------------------------------------------------------------

def list_categories() -> List[Dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM categories ORDER BY is_default DESC, created_at ASC"
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["keywords"] = json.loads(d.get("keywords") or "[]")
            d["sender_patterns"] = json.loads(d.get("sender_patterns") or "[]")
            result.append(d)
        return result
    finally:
        conn.close()


def create_category(
    slug: str, name: str, description: str, color: str,
    keywords: List[str] = None, action: str = "auto", action_description: str = "",
    status: str = "approved", is_llm_suggested: bool = False,
) -> Dict:
    now = datetime.utcnow().isoformat()
    kw_json = json.dumps(keywords or [])
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO categories "
            "(slug, name, description, keywords, action, action_description, color, is_default, created_at, status, is_llm_suggested) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (slug, name, description, kw_json, action, action_description or "", color, now, status, 1 if is_llm_suggested else 0),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM categories WHERE slug = ?", (slug,)).fetchone()
        d = dict(row)
        d["keywords"] = json.loads(d.get("keywords") or "[]")
        return d
    finally:
        conn.close()


def update_category(
    slug: str, description: str = None, keywords: List[str] = None,
    action: str = None, action_description: str = None, color: str = None,
    sender_patterns: List[str] = None,
) -> Optional[Dict]:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM categories WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        fields, values = [], []
        if description is not None:
            fields.append("description = ?"); values.append(description)
        if keywords is not None:
            fields.append("keywords = ?"); values.append(json.dumps(keywords))
        if sender_patterns is not None:
            fields.append("sender_patterns = ?"); values.append(json.dumps(sender_patterns))
        if action is not None:
            fields.append("action = ?"); values.append(action)
        if action_description is not None:
            fields.append("action_description = ?"); values.append(action_description)
        if color is not None:
            fields.append("color = ?"); values.append(color)
        if fields:
            values.append(slug)
            conn.execute(f"UPDATE categories SET {', '.join(fields)} WHERE slug = ?", values)
            conn.commit()
        row = conn.execute("SELECT * FROM categories WHERE slug = ?", (slug,)).fetchone()
        d = dict(row)
        d["keywords"] = json.loads(d.get("keywords") or "[]")
        d["sender_patterns"] = json.loads(d.get("sender_patterns") or "[]")
        return d
    finally:
        conn.close()


def approve_category(slug: str) -> bool:
    """Promote a pending LLM-suggested category to approved."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return False
        conn.execute(
            "UPDATE categories SET status='approved', is_llm_suggested=0 WHERE slug=?",
            (slug,),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def reject_category(slug: str) -> bool:
    """
    Reject a category: reassign its emails to 'other' and mark status=rejected.
    """
    conn = get_connection()
    try:
        row = conn.execute("SELECT slug FROM categories WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return False
        # Ensure 'other' category exists
        other = conn.execute("SELECT slug FROM categories WHERE slug='other'").fetchone()
        if not other:
            now = datetime.utcnow().isoformat()
            conn.execute(
                "INSERT OR IGNORE INTO categories "
                "(slug, name, description, color, is_default, created_at, status, is_llm_suggested) "
                "VALUES ('other', 'Other', 'Uncategorised emails', '#aaaaaa', 0, ?, 'approved', 0)",
                (now,),
            )
        # Reassign emails that carry this slug
        rows = conn.execute(
            "SELECT id, categories, folder FROM emails WHERE categories LIKE ?",
            (f'%"{slug}"%',),
        ).fetchall()
        for r in rows:
            cats = json.loads(r["categories"] or "[]")
            cats = [c for c in cats if c != slug]
            if not cats:
                cats = ["other"]
            elif "other" not in cats:
                cats.append("other")
            folder = "other" if r["folder"] == slug else r["folder"]
            conn.execute(
                "UPDATE emails SET categories=?, folder=? WHERE id=?",
                (json.dumps(cats), folder, r["id"]),
            )
        conn.execute("UPDATE categories SET status='rejected' WHERE slug=?", (slug,))
        conn.commit()
        return True
    finally:
        conn.close()


def reapprove_category(slug: str) -> bool:
    """Re-approve a previously rejected category."""
    return approve_category(slug)


# ---------------------------------------------------------------------------
# Email operations
# ---------------------------------------------------------------------------

def insert_email(email: Dict[str, Any], is_mock: bool = False) -> str:
    """Insert (or replace) an email record. Returns the email ID."""
    email_id = email.get("id") or str(uuid.uuid4())
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO emails
                (id, message_id, subject, sender, recipient, received_at, body, raw_headers, is_mock, graph_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email_id,
                email.get("message_id", email_id),
                email.get("subject", "(No Subject)"),
                email.get("sender", ""),
                email.get("recipient", ""),
                email.get("received_at", datetime.utcnow().isoformat()),
                email.get("body", ""),
                json.dumps(email.get("raw_headers", {})),
                1 if is_mock else 0,
                email.get("imap_uid"),
            ),
        )
        conn.commit()
        return email_id
    finally:
        conn.close()


def update_email_categorization(
    email_id: str,
    categories: List[str],
    folder: Optional[str],
    needs_attention: bool,
    attention_reason: Optional[str],
    reasoning: str,
    scores: Dict[str, int] = None,
):
    conn = get_connection()
    try:
        _scores = scores or {}
        conn.execute(
            """
            UPDATE emails SET
                categories         = ?,
                ecomm_score        = ?,
                financial_score    = ?,
                personal_score     = ?,
                folder             = ?,
                needs_attention    = ?,
                attention_reason   = ?,
                category_reasoning = ?,
                processed_at       = ?
            WHERE id = ?
            """,
            (
                json.dumps(categories),
                _scores.get("ecomm", 0),
                _scores.get("financial", 0),
                _scores.get("personal", 0),
                folder,
                1 if needs_attention else 0,
                attention_reason,
                reasoning,
                datetime.utcnow().isoformat(),
                email_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_email(email_id: str) -> Optional[Dict]:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
        if row:
            d = dict(row)
            d["categories"] = json.loads(d.get("categories") or "[]")
            return d
        return None
    finally:
        conn.close()


def list_emails(
    category: Optional[str] = None,
    needs_attention: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
) -> List[Dict]:
    conn = get_connection()
    try:
        query = "SELECT * FROM emails WHERE processed_at IS NOT NULL AND is_mock = 0"
        params: list = []
        if category:
            query += ' AND categories LIKE ?'
            params.append(f'%"{category}"%')
        if needs_attention is not None:
            query += " AND needs_attention = ?"
            params.append(1 if needs_attention else 0)
        query += " ORDER BY received_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(query, params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["categories"] = json.loads(d.get("categories") or "[]")
            result.append(d)
        return result
    finally:
        conn.close()


def email_already_processed(message_id: str) -> bool:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id FROM emails WHERE message_id = ?", (message_id,)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def get_email_by_message_id(message_id: str) -> Optional[Dict]:
    """Return the stored email dict for a given internet message-id, or None."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, folder, categories, graph_id FROM emails WHERE message_id = ?", (message_id,)
        ).fetchone()
        if row:
            d = dict(row)
            d["categories"] = json.loads(d.get("categories") or "[]")
            return d
        return None
    finally:
        conn.close()


def delete_email(email_id: str):
    """Remove an email record (kept for compatibility; prefer set_email_action)."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM emails WHERE id = ?", (email_id,))
        conn.commit()
    finally:
        conn.close()


def set_email_action(email_id: str, action: str):
    """Record the final action taken on an email (e.g. 'no_reply_needed', 'draft_reply')."""
    conn = get_connection()
    try:
        conn.execute("UPDATE emails SET action = ? WHERE id = ?", (action, email_id))
        conn.commit()
    finally:
        conn.close()


def resolve_email(email_id: str):
    """Mark an email as resolved (draft approved or rejected)."""
    conn = get_connection()
    try:
        conn.execute("UPDATE emails SET resolved = 1 WHERE id = ?", (email_id,))
        conn.commit()
    finally:
        conn.close()


def list_pending_emails(
    category: Optional[str] = None,
    needs_attention: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
) -> List[Dict]:
    """Return only unresolved, actionable emails (excludes no_reply_needed)."""
    conn = get_connection()
    try:
        query = (
            "SELECT * FROM emails "
            "WHERE processed_at IS NOT NULL AND is_mock = 0 AND resolved = 0 "
            "AND (action IS NULL OR action != 'no_reply_needed')"
        )
        params: list = []
        if category:
            query += " AND categories LIKE ?"
            params.append(f'%"{category}"%')
        if needs_attention is not None:
            query += " AND needs_attention = ?"
            params.append(1 if needs_attention else 0)
        query += " ORDER BY received_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(query, params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["categories"] = json.loads(d.get("categories") or "[]")
            result.append(d)
        return result
    finally:
        conn.close()


def list_all_emails(
    category: Optional[str] = None,
    needs_attention: Optional[bool] = None,
    limit: int = 200,
    offset: int = 0,
) -> List[Dict]:
    """Return ALL processed real emails — for admin learning mode."""
    conn = get_connection()
    try:
        query = "SELECT * FROM emails WHERE processed_at IS NOT NULL AND is_mock = 0"
        params: list = []
        if category:
            query += " AND categories LIKE ?"
            params.append(f'%"{category}"%')
        if needs_attention is not None:
            query += " AND needs_attention = ?"
            params.append(1 if needs_attention else 0)
        query += " ORDER BY received_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(query, params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["categories"] = json.loads(d.get("categories") or "[]")
            result.append(d)
        return result
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Draft operations
# ---------------------------------------------------------------------------

def insert_draft(
    email_id: str,
    draft_content: str,
    tone: str,
    key_points: List[str],
    is_critical: bool,
    criticality_reason: Optional[str],
    priority: str,
) -> str:
    draft_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO drafts
                (id, email_id, draft_content, tone, key_points, is_critical,
                 criticality_reason, priority, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                draft_id, email_id, draft_content, tone,
                json.dumps(key_points), 1 if is_critical else 0,
                criticality_reason, priority, now, now,
            ),
        )
        conn.commit()
        return draft_id
    finally:
        conn.close()


def update_draft_status(draft_id: str, status: str):
    """Update draft status and mark linked email as resolved."""
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE drafts SET status = ?, updated_at = ? WHERE id = ?",
            (status, now, draft_id),
        )
        row = conn.execute("SELECT email_id FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if row:
            conn.execute("UPDATE emails SET resolved = 1 WHERE id = ?", (row["email_id"],))
        conn.commit()
    finally:
        conn.close()


def get_draft(draft_id: str) -> Optional[Dict]:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if row:
            d = dict(row)
            d["key_points"] = json.loads(d.get("key_points") or "[]")
            return d
        return None
    finally:
        conn.close()


def list_drafts(status: Optional[str] = None, limit: int = 100) -> List[Dict]:
    conn = get_connection()
    try:
        query = (
            "SELECT d.*, e.subject, e.sender, e.categories "
            "FROM drafts d JOIN emails e ON d.email_id = e.id"
        )
        params: list = []
        if status:
            query += " WHERE d.status = ?"
            params.append(status)
        query += " ORDER BY d.created_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["key_points"] = json.loads(d.get("key_points") or "[]")
            d["categories"] = json.loads(d.get("categories") or "[]")
            result.append(d)
        return result
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Daily summary
# ---------------------------------------------------------------------------

def get_daily_summary(target_date: str) -> Dict:
    """Return a structured summary of actions taken on a given date (YYYY-MM-DD)."""
    conn = get_connection()
    try:
        def count(sql, params=()):
            return conn.execute(sql, params).fetchone()[0]

        base = "FROM emails WHERE DATE(received_at) = ? AND is_mock = 0"

        total     = count(f"SELECT COUNT(*) {base}", (target_date,))
        ecomm     = count(f'SELECT COUNT(*) {base} AND categories LIKE \'%"ecomm"%\'', (target_date,))
        financial = count(f'SELECT COUNT(*) {base} AND categories LIKE \'%"financial"%\'', (target_date,))
        personal  = count(f'SELECT COUNT(*) {base} AND categories LIKE \'%"personal"%\'', (target_date,))
        attention = count(f"SELECT COUNT(*) {base} AND needs_attention = 1", (target_date,))

        custom_cats = conn.execute("SELECT slug, name FROM categories WHERE is_default = 0").fetchall()
        custom_counts = {}
        for row in custom_cats:
            n = count(
                f"SELECT COUNT(*) {base} AND categories LIKE ?",
                (target_date, f'%"{row["slug"]}"%'),
            )
            if n > 0:
                custom_counts[row["name"]] = n

        draft_base = (
            "FROM drafts d JOIN emails e ON d.email_id = e.id "
            "WHERE DATE(e.received_at) = ? AND e.is_mock = 0"
        )
        drafts_total    = count(f"SELECT COUNT(*) {draft_base}", (target_date,))
        drafts_pending  = count(f"SELECT COUNT(*) {draft_base} AND d.status = 'pending'", (target_date,))
        drafts_approved = count(f"SELECT COUNT(*) {draft_base} AND d.status = 'approved'", (target_date,))
        drafts_rejected = count(f"SELECT COUNT(*) {draft_base} AND d.status = 'rejected'", (target_date,))

        archived_rows = conn.execute(
            "SELECT e.subject, e.sender, e.categories, e.attention_reason, "
            "d.draft_content, d.status, d.updated_at, d.is_critical, d.criticality_reason "
            f"{draft_base} AND d.status IN ('approved','rejected') "
            "ORDER BY d.updated_at DESC",
            (target_date,),
        ).fetchall()
        archived = []
        for r in archived_rows:
            d = dict(r)
            d["categories"] = json.loads(d.get("categories") or "[]")
            archived.append(d)

        attention_rows = conn.execute(
            "SELECT subject, sender, categories, attention_reason "
            f"{base} AND needs_attention = 1 AND resolved = 0 "
            "ORDER BY received_at DESC",
            (target_date,),
        ).fetchall()
        pending_attention = []
        for r in attention_rows:
            d = dict(r)
            d["categories"] = json.loads(d.get("categories") or "[]")
            pending_attention.append(d)

        return {
            "date": target_date,
            "total_processed": total,
            "categories": {
                "ecomm": ecomm, "financial": financial, "personal": personal,
                **custom_counts,
            },
            "needs_attention": attention,
            "drafts": {
                "total": drafts_total, "pending": drafts_pending,
                "approved": drafts_approved, "rejected": drafts_rejected,
            },
            "archived_items": archived,
            "pending_attention_items": pending_attention,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Stats operations
# ---------------------------------------------------------------------------

def compute_daily_stats(target_date: Optional[str] = None) -> Dict:
    if target_date is None:
        target_date = date.today().isoformat()
    conn = get_connection()
    try:
        def count(sql, *args):
            return conn.execute(sql, args).fetchone()[0]

        total     = count(
            "SELECT COUNT(*) FROM emails WHERE DATE(received_at)=? AND processed_at IS NOT NULL AND is_mock=0",
            target_date,
        )
        ecomm     = count(
            "SELECT COUNT(*) FROM emails WHERE DATE(received_at)=? AND categories LIKE '%\"ecomm\"%' AND is_mock=0",
            target_date,
        )
        financial = count(
            "SELECT COUNT(*) FROM emails WHERE DATE(received_at)=? AND categories LIKE '%\"financial\"%' AND is_mock=0",
            target_date,
        )
        personal  = count(
            "SELECT COUNT(*) FROM emails WHERE DATE(received_at)=? AND categories LIKE '%\"personal\"%' AND is_mock=0",
            target_date,
        )
        needs_attn = count(
            "SELECT COUNT(*) FROM emails WHERE DATE(received_at)=? AND needs_attention=1 AND is_mock=0",
            target_date,
        )
        drafts_pending = count("SELECT COUNT(*) FROM drafts WHERE status='pending'")

        now = datetime.utcnow().isoformat()
        stats = {
            "date": target_date,
            "total_scanned": total,
            "ecomm_count": ecomm,
            "financial_count": financial,
            "personal_count": personal,
            "needs_attention_count": needs_attn,
            "drafts_pending_count": drafts_pending,
            "computed_at": now,
        }
        conn.execute(
            """
            INSERT OR REPLACE INTO daily_stats
                (date, total_scanned, ecomm_count, financial_count, personal_count,
                 needs_attention_count, drafts_pending_count, computed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (target_date, total, ecomm, financial, personal, needs_attn, drafts_pending, now),
        )
        conn.commit()
        return stats
    finally:
        conn.close()


def get_current_stats() -> Dict:
    """Live stats (not from cache) for dashboard."""
    conn = get_connection()
    try:
        def count(sql):
            return conn.execute(sql).fetchone()[0]

        today = date.today().isoformat()
        result = {
            "total_all_time": count(
                "SELECT COUNT(*) FROM emails WHERE processed_at IS NOT NULL AND is_mock=0"
            ),
            "total_today": count(
                f"SELECT COUNT(*) FROM emails WHERE DATE(received_at)='{today}' AND processed_at IS NOT NULL AND is_mock=0"
            ),
            "ecomm_count": count(
                "SELECT COUNT(*) FROM emails WHERE categories LIKE '%\"ecomm\"%' AND is_mock=0"
            ),
            "financial_count": count(
                "SELECT COUNT(*) FROM emails WHERE categories LIKE '%\"financial\"%' AND is_mock=0"
            ),
            "personal_count": count(
                "SELECT COUNT(*) FROM emails WHERE categories LIKE '%\"personal\"%' AND is_mock=0"
            ),
            "needs_attention_count": count(
                "SELECT COUNT(*) FROM emails WHERE needs_attention=1 AND is_mock=0"
            ),
            "drafts_pending_count": count(
                "SELECT COUNT(*) FROM drafts WHERE status='pending'"
            ),
            "drafts_approved_count": count(
                "SELECT COUNT(*) FROM drafts WHERE status='approved'"
            ),
            "as_of": datetime.utcnow().isoformat(),
        }
        custom_cats = conn.execute(
            "SELECT slug FROM categories WHERE is_default=0"
        ).fetchall()
        custom_counts = {}
        for row in custom_cats:
            slug = row["slug"]
            n = conn.execute(
                "SELECT COUNT(*) FROM emails WHERE categories LIKE ? AND is_mock=0",
                (f'%"{slug}"%',),
            ).fetchone()[0]
            custom_counts[slug] = n
        result["custom_category_counts"] = custom_counts
        # Include last scan result for UI (table may not exist in older DBs)
        try:
            row = conn.execute("SELECT completed_at, success, emails_processed, error_message FROM last_scan WHERE id = 1").fetchone()
            if row:
                result["last_scan"] = {
                    "completed_at": row["completed_at"],
                    "success": bool(row["success"]),
                    "emails_processed": row["emails_processed"],
                    "error_message": row["error_message"],
                }
            else:
                result["last_scan"] = None
        except sqlite3.OperationalError:
            result["last_scan"] = None
        return result
    finally:
        conn.close()


def set_last_scan_result(success: bool, emails_processed: int = 0, error_message: Optional[str] = None):
    """Record the result of the last pipeline run for the UI."""
    try:
        conn = get_connection()
        try:
            now = datetime.utcnow().isoformat()
            conn.execute(
                "INSERT OR REPLACE INTO last_scan (id, completed_at, success, emails_processed, error_message) "
                "VALUES (1, ?, ?, ?, ?)",
                (now, 1 if success else 0, emails_processed, error_message),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        pass  # last_scan table may not exist in older DBs


def get_stats_history(days: int = 7) -> List[Dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM daily_stats ORDER BY date DESC LIMIT ?", (days,)
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Settings operations
# ---------------------------------------------------------------------------

def get_all_settings() -> Dict[str, str]:
    conn = get_connection()
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}
    finally:
        conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def set_setting(key: str, value: str):
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, now),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# OAuth2 token operations
# ---------------------------------------------------------------------------

def get_oauth_token(username: str) -> Optional[Dict]:
    """Return the stored OAuth2 token row for *username*, or None if not found."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM oauth_tokens WHERE username = ?", (username,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def upsert_oauth_token(
    username: str,
    access_token: str,
    refresh_token: str,
    expires_at: str,
    scope: str = "",
) -> None:
    """Insert or replace an OAuth2 token row."""
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO oauth_tokens
                (username, provider, access_token, refresh_token, expires_at, scope, created_at, updated_at)
            VALUES (?, 'microsoft', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                access_token  = excluded.access_token,
                refresh_token = excluded.refresh_token,
                expires_at    = excluded.expires_at,
                scope         = excluded.scope,
                updated_at    = excluded.updated_at
            """,
            (username, access_token, refresh_token, expires_at, scope, now, now),
        )
        conn.commit()
    finally:
        conn.close()


def delete_oauth_token(username: str) -> None:
    """Remove the stored OAuth2 token for *username*."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM oauth_tokens WHERE username = ?", (username,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# User / auth operations
# ---------------------------------------------------------------------------

def get_user(username: str) -> Optional[Dict]:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT username, password_hash, salt, role, reclassification_access FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Feedback / learning operations
# ---------------------------------------------------------------------------

def insert_feedback(
    email_id: str,
    subject: str,
    sender: str,
    body_snippet: str,
    original_category: str,
    corrected_category: str,
) -> Dict:
    """Record a user correction for in-context learning."""
    fid = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            """INSERT INTO email_feedback
               (id, email_id, subject, sender, body_snippet,
                original_category, corrected_category, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (fid, email_id, subject, sender, body_snippet,
             original_category, corrected_category, now),
        )
        conn.commit()
        return {"id": fid, "corrected_category": corrected_category, "created_at": now}
    finally:
        conn.close()


def get_feedback_examples(limit: int = 30) -> List[Dict]:
    """Return the most recent user corrections for few-shot prompt injection."""
    conn = get_connection()
    try:
        rows = conn.execute(
            """SELECT subject, sender, body_snippet,
                      original_category, corrected_category
               FROM email_feedback
               ORDER BY created_at DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_email_category(email_id: str, new_category: str) -> bool:
    """Overwrite the primary category of an email after user correction."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT categories, folder FROM emails WHERE id = ?", (email_id,)
        ).fetchone()
        if not row:
            return False
        cats = [new_category]
        conn.execute(
            "UPDATE emails SET categories = ?, folder = ? WHERE id = ?",
            (json.dumps(cats), new_category, email_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def get_feedback_count() -> int:
    conn = get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM email_feedback").fetchone()[0]
    finally:
        conn.close()


def increment_llm_suggestion(slug: str, name: str) -> None:
    """Record or increment a frequency counter for an LLM-suggested category slug."""
    now = datetime.utcnow().isoformat()
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO llm_category_suggestions (slug, name, count, last_seen)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(slug) DO UPDATE SET
                count     = count + 1,
                last_seen = excluded.last_seen
            """,
            (slug, name, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_llm_suggestions(min_count: int = 1) -> List[Dict]:
    """Return LLM-suggested category slugs with their frequency counts."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT slug, name, count, last_seen FROM llm_category_suggestions "
            "WHERE count >= ? ORDER BY count DESC",
            (min_count,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def cleanup_old_emails(retention_days: int = 10) -> int:
    """Delete emails (and their drafts) older than retention_days. Returns count deleted."""
    conn = get_connection()
    try:
        cutoff = (datetime.utcnow() - timedelta(days=retention_days)).isoformat()
        # Delete associated drafts first (foreign key relationship)
        conn.execute(
            "DELETE FROM drafts WHERE email_id IN "
            "(SELECT id FROM emails WHERE received_at < ? AND is_mock = 0)",
            (cutoff,),
        )
        result = conn.execute(
            "DELETE FROM emails WHERE received_at < ? AND is_mock = 0",
            (cutoff,),
        )
        deleted = result.rowcount
        conn.commit()
        return deleted
    finally:
        conn.close()

