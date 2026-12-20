"""SQLite persistence for agendas, users, memberships and curated events."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "agendas.db"

# Bootstrap schema so the app works after `git pull` even before
# `pip install` / `flask db upgrade` (Flask-Migrate remains optional).
_SCHEMA = """
CREATE TABLE IF NOT EXISTS agendas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('scraper', 'curated')),
    scraper_package TEXT,
    notify_email TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_superadmin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agenda_members (
    agenda_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('editor', 'admin_agenda')),
    PRIMARY KEY (agenda_id, user_id),
    FOREIGN KEY (agenda_id) REFERENCES agendas(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agenda_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    date_from TEXT NOT NULL,
    date_to TEXT NOT NULL,
    time_text TEXT,
    venue TEXT,
    category TEXT,
    detail_url TEXT,
    price_text TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (agenda_id) REFERENCES agendas(id) ON DELETE CASCADE,
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agenda_id INTEGER NOT NULL,
    client_id TEXT,
    title TEXT NOT NULL,
    date_from TEXT NOT NULL,
    date_to TEXT NOT NULL,
    time_text TEXT,
    venue TEXT,
    category TEXT,
    detail_url TEXT,
    price_text TEXT,
    sender_name TEXT,
    sender_note TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected')),
    published_event_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    reviewed_at TEXT,
    reviewed_by INTEGER,
    FOREIGN KEY (agenda_id) REFERENCES agendas(id) ON DELETE CASCADE,
    FOREIGN KEY (published_event_id) REFERENCES events(id) ON DELETE SET NULL,
    FOREIGN KEY (reviewed_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_events_agenda_date ON events(agenda_id, date_from);
CREATE INDEX IF NOT EXISTS idx_pending_agenda_status ON pending_events(agenda_id, status);
"""


def db_path() -> Path:
    raw = (os.environ.get("DATABASE_PATH") or "").strip()
    return Path(raw) if raw else DEFAULT_DB_PATH


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """
    Create/upgrade SQLite schema (idempotent) and seed defaults.

    Safe after a bare `git pull` without pip/migrate. When Flask-Migrate is
    installed, `flask db upgrade` remains the preferred path for new changes.
    """
    db_path().parent.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript(_SCHEMA)
        _migrate_pending_events(conn)
    seed_db()


def seed_db() -> None:
    """Idempotent seed (zaragoza agenda, admin, notify/SMTP defaults)."""
    _seed()


def _tables_ready(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agendas'"
    ).fetchone()
    return row is not None


def _migrate_pending_events(conn: sqlite3.Connection) -> None:
    """Add columns/indexes introduced after the first pending_events schema."""
    cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(pending_events)").fetchall()
    }
    if not cols:
        return
    if "client_id" not in cols:
        conn.execute("ALTER TABLE pending_events ADD COLUMN client_id TEXT")
    if "published_event_id" not in cols:
        conn.execute("ALTER TABLE pending_events ADD COLUMN published_event_id INTEGER")
    if "updated_at" not in cols:
        conn.execute("ALTER TABLE pending_events ADD COLUMN updated_at TEXT")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_agenda_client
            ON pending_events(agenda_id, client_id) WHERE client_id IS NOT NULL
        """
    )


def contribute_feature_enabled() -> bool:
    """
    True when public contributions can work on this server.

    Hidden until there is runtime config (.env or SECRET_KEY from the
    environment) and a migrated SQLite DB with pending_events.
    """
    has_env_file = (ROOT / ".env").is_file()
    has_runtime_secrets = bool((os.environ.get("SECRET_KEY") or "").strip())
    if not has_env_file and not has_runtime_secrets:
        return False

    path = db_path()
    if not path.is_file():
        return False

    try:
        with get_db() as conn:
            if not _tables_ready(conn):
                return False
            row = conn.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'pending_events'
                """
            ).fetchone()
            return row is not None
    except OSError:
        return False
    except sqlite3.Error:
        return False


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _seed() -> None:
    with get_db() as conn:
        if not _tables_ready(conn):
            return
        row = conn.execute(
            "SELECT id FROM agendas WHERE slug = ?", ("zaragoza",)
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO agendas (slug, name, kind, scraper_package, notify_email, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    "zaragoza",
                    "Zaragoza",
                    "scraper",
                    "scraper.zaragoza",
                    os.environ.get("NOTIFY_EMAIL") or None,
                    _now(),
                ),
            )

        admin_email = (os.environ.get("ADMIN_EMAIL") or "").strip().lower()
        admin_password = os.environ.get("ADMIN_PASSWORD") or ""
        if admin_email and admin_password:
            existing = conn.execute(
                "SELECT id FROM users WHERE email = ?", (admin_email,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO users (email, password_hash, is_superadmin, created_at)
                    VALUES (?, ?, 1, ?)
                    """,
                    (admin_email, generate_password_hash(admin_password), _now()),
                )
            else:
                conn.execute(
                    "UPDATE users SET is_superadmin = 1 WHERE id = ?",
                    (existing["id"],),
                )

        # Default notify email setting from legacy ZaC if missing.
        if conn.execute("SELECT 1 FROM settings WHERE key = ?", ("notify_email",)).fetchone() is None:
            notify = (os.environ.get("NOTIFY_EMAIL") or "belobal@proton.me").strip()
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                ("notify_email", notify),
            )

        # Seed SMTP settings from env only when the key is still missing.
        _seed_smtp_settings(conn)


SMTP_SETTING_KEYS = (
    "smtp_host",
    "smtp_port",
    "smtp_user",
    "smtp_password",
    "smtp_from",
    "smtp_tls",
    "smtp_ssl",
)

_SMTP_ENV_MAP = {
    "smtp_host": "SMTP_HOST",
    "smtp_port": "SMTP_PORT",
    "smtp_user": "SMTP_USER",
    "smtp_password": "SMTP_PASSWORD",
    "smtp_from": "SMTP_FROM",
    "smtp_tls": "SMTP_TLS",
    "smtp_ssl": "SMTP_SSL",
}


def _seed_smtp_settings(conn: sqlite3.Connection) -> None:
    defaults = {
        "smtp_host": (os.environ.get("SMTP_HOST") or "").strip(),
        "smtp_port": (os.environ.get("SMTP_PORT") or "587").strip() or "587",
        "smtp_user": (os.environ.get("SMTP_USER") or "").strip(),
        "smtp_password": os.environ.get("SMTP_PASSWORD") or "",
        "smtp_from": (os.environ.get("SMTP_FROM") or "").strip(),
        "smtp_tls": (os.environ.get("SMTP_TLS") or "1").strip() or "1",
        "smtp_ssl": (os.environ.get("SMTP_SSL") or "0").strip() or "0",
    }
    for key, value in defaults.items():
        exists = conn.execute(
            "SELECT 1 FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if exists is None:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def get_setting(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default


def set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )


def get_smtp_settings() -> Dict[str, str]:
    """SMTP config from DB, falling back to environment for missing keys."""
    out: Dict[str, str] = {}
    with get_db() as conn:
        for key in SMTP_SETTING_KEYS:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if row is not None:
                out[key] = str(row["value"] if row["value"] is not None else "")
            else:
                env_key = _SMTP_ENV_MAP.get(key, "")
                if key == "smtp_port":
                    out[key] = (os.environ.get(env_key) or "587").strip() or "587"
                elif key == "smtp_tls":
                    out[key] = (os.environ.get(env_key) or "1").strip() or "1"
                elif key == "smtp_ssl":
                    out[key] = (os.environ.get(env_key) or "0").strip() or "0"
                elif key == "smtp_password":
                    out[key] = os.environ.get(env_key) or ""
                else:
                    out[key] = (os.environ.get(env_key) or "").strip()
    return out


def update_smtp_settings(data: Dict[str, str], *, keep_password_if_blank: bool = True) -> None:
    """Persist SMTP settings. Blank password keeps the previous value when requested."""
    with get_db() as conn:
        for key in SMTP_SETTING_KEYS:
            if key not in data:
                continue
            value = data[key]
            if key == "smtp_password" and keep_password_if_blank and value == "":
                continue
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )


def get_agenda_by_slug(slug: str, active_only: bool = True) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        if active_only:
            row = conn.execute(
                "SELECT * FROM agendas WHERE slug = ? AND active = 1", (slug,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM agendas WHERE slug = ?", (slug,)
            ).fetchone()
        return dict(row) if row else None


def get_agenda_by_id(agenda_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM agendas WHERE id = ?", (agenda_id,)).fetchone()
        return dict(row) if row else None


def list_agendas(active_only: bool = False) -> List[Dict[str, Any]]:
    with get_db() as conn:
        q = "SELECT * FROM agendas"
        if active_only:
            q += " WHERE active = 1"
        q += " ORDER BY kind, name COLLATE NOCASE"
        return [dict(r) for r in conn.execute(q).fetchall()]


def create_agenda(
    slug: str,
    name: str,
    kind: str,
    scraper_package: Optional[str] = None,
    notify_email: Optional[str] = None,
) -> int:
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO agendas (slug, name, kind, scraper_package, notify_email, active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (slug, name, kind, scraper_package, notify_email, _now()),
        )
        return int(cur.lastrowid)


def update_agenda(agenda_id: int, **fields: Any) -> None:
    allowed = {"name", "kind", "scraper_package", "notify_email", "active", "slug"}
    cols = {k: v for k, v in fields.items() if k in allowed}
    if not cols:
        return
    sets = ", ".join(f"{k} = ?" for k in cols)
    vals = list(cols.values()) + [agenda_id]
    with get_db() as conn:
        conn.execute(f"UPDATE agendas SET {sets} WHERE id = ?", vals)


def get_user_by_email(email: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def list_users() -> List[Dict[str, Any]]:
    with get_db() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT id, email, is_superadmin, created_at FROM users ORDER BY email"
            ).fetchall()
        ]


def create_user(email: str, password: str, is_superadmin: bool = False) -> int:
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (email, password_hash, is_superadmin, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                email.strip().lower(),
                generate_password_hash(password),
                1 if is_superadmin else 0,
                _now(),
            ),
        )
        return int(cur.lastrowid)


def set_user_password(user_id: int, password: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(password), user_id),
        )


def add_member(agenda_id: int, user_id: int, role: str = "editor") -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO agenda_members (agenda_id, user_id, role)
            VALUES (?, ?, ?)
            ON CONFLICT(agenda_id, user_id) DO UPDATE SET role = excluded.role
            """,
            (agenda_id, user_id, role),
        )


def remove_member(agenda_id: int, user_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM agenda_members WHERE agenda_id = ? AND user_id = ?",
            (agenda_id, user_id),
        )


def list_members(agenda_id: int) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT u.id AS user_id, u.email, m.role
            FROM agenda_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.agenda_id = ?
            ORDER BY u.email
            """,
            (agenda_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def user_can_edit_agenda(user_id: int, agenda_id: int) -> bool:
    user = get_user_by_id(user_id)
    if not user:
        return False
    if user.get("is_superadmin"):
        return True
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM agenda_members
            WHERE agenda_id = ? AND user_id = ?
            """,
            (agenda_id, user_id),
        ).fetchone()
        return row is not None


def list_curated_events(agenda_id: int) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM events
            WHERE agenda_id = ?
            ORDER BY date_from, venue COLLATE NOCASE, title COLLATE NOCASE
            """,
            (agenda_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_event(event_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return dict(row) if row else None


def create_event(agenda_id: int, data: Dict[str, Any], created_by: Optional[int]) -> int:
    now = _now()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO events (
                agenda_id, title, date_from, date_to, time_text, venue, category,
                detail_url, price_text, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agenda_id,
                data["title"],
                data["date_from"],
                data.get("date_to") or data["date_from"],
                data.get("time_text") or None,
                data.get("venue") or None,
                data.get("category") or None,
                data.get("detail_url") or None,
                data.get("price_text") or None,
                created_by,
                now,
                now,
            ),
        )
        return int(cur.lastrowid)


def update_event(event_id: int, data: Dict[str, Any]) -> None:
    with get_db() as conn:
        conn.execute(
            """
            UPDATE events SET
                title = ?, date_from = ?, date_to = ?, time_text = ?, venue = ?,
                category = ?, detail_url = ?, price_text = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                data["title"],
                data["date_from"],
                data.get("date_to") or data["date_from"],
                data.get("time_text") or None,
                data.get("venue") or None,
                data.get("category") or None,
                data.get("detail_url") or None,
                data.get("price_text") or None,
                _now(),
                event_id,
            ),
        )


def delete_event(event_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))


def list_published_contribution_events() -> List[Dict[str, Any]]:
    """Published DB events for scraper (city) agendas, with contributor metadata."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT e.*,
                   a.slug AS agenda_slug,
                   a.name AS agenda_name,
                   p.id AS pending_id,
                   p.sender_name,
                   p.sender_note,
                   p.status AS pending_status
            FROM events e
            JOIN agendas a ON a.id = e.agenda_id
            LEFT JOIN pending_events p ON p.id = (
                SELECT pe.id FROM pending_events pe
                WHERE pe.published_event_id = e.id
                ORDER BY pe.id DESC
                LIMIT 1
            )
            WHERE a.kind = 'scraper'
            ORDER BY e.date_from DESC, e.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def count_published_contribution_events() -> int:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM events e
            JOIN agendas a ON a.id = e.agenda_id
            WHERE a.kind = 'scraper'
            """
        ).fetchone()
        return int(row["n"]) if row else 0


def get_pending_for_published_event(event_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT * FROM pending_events
            WHERE published_event_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (event_id,),
        ).fetchone()
        return dict(row) if row else None


def sync_pending_from_published_event(pending_id: int, data: Dict[str, Any]) -> None:
    """Keep the approved proposal row aligned after an admin correction."""
    with get_db() as conn:
        conn.execute(
            """
            UPDATE pending_events SET
                title = ?, date_from = ?, date_to = ?, time_text = ?, venue = ?,
                category = ?, detail_url = ?, price_text = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                data["title"],
                data["date_from"],
                data.get("date_to") or data["date_from"],
                data.get("time_text") or None,
                data.get("venue") or None,
                data.get("category") or None,
                data.get("detail_url") or None,
                data.get("price_text") or None,
                _now(),
                pending_id,
            ),
        )


def create_pending_events(
    agenda_id: int,
    events: List[Dict[str, Any]],
    sender_name: str = "",
    sender_note: str = "",
) -> int:
    """Insert many pending event rows; returns count inserted."""
    n = 0
    for data in events:
        title = (data.get("title") or "").strip()
        date_from = (data.get("date_from") or "").strip()
        if not title or not date_from:
            continue
        upsert_pending_by_client_id(
            agenda_id,
            client_id=(data.get("client_id") or "").strip() or None,
            data=data,
            sender_name=sender_name,
            sender_note=sender_note,
        )
        n += 1
    return n


def get_pending_by_client_id(
    agenda_id: int, client_id: str
) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT * FROM pending_events
            WHERE agenda_id = ? AND client_id = ?
            """,
            (agenda_id, client_id),
        ).fetchone()
        return dict(row) if row else None


def upsert_pending_by_client_id(
    agenda_id: int,
    client_id: Optional[str],
    data: Dict[str, Any],
    sender_name: str = "",
    sender_note: str = "",
) -> Dict[str, Any]:
    """
    Create or update a contribution identified by client_id.

    Returns dict with keys: id, client_id, created (bool), notify (bool),
    previous_status (str|None).
    notify is False when updating a still-pending proposal (no new email).
    """
    title = (data.get("title") or "").strip()
    date_from = (data.get("date_from") or "").strip()
    if not title or not date_from:
        raise ValueError("title and date_from required")

    date_to = (data.get("date_to") or date_from).strip() or date_from
    time_text = (data.get("time_text") or "").strip() or None
    venue = (data.get("venue") or "").strip() or None
    category = (data.get("category") or "").strip() or None
    detail_url = (data.get("detail_url") or "").strip() or None
    price_text = (data.get("price_text") or "").strip() or None
    sender_name_v = (sender_name or "").strip() or None
    sender_note_v = (sender_note or "").strip() or None
    now = _now()
    cid = (client_id or "").strip() or None

    with get_db() as conn:
        existing = None
        if cid:
            existing = conn.execute(
                """
                SELECT * FROM pending_events
                WHERE agenda_id = ? AND client_id = ?
                """,
                (agenda_id, cid),
            ).fetchone()

        if existing:
            prev_status = str(existing["status"])
            # Still awaiting review: silent update. After review: reopen + notify.
            notify = prev_status != "pending"
            conn.execute(
                """
                UPDATE pending_events SET
                    title = ?, date_from = ?, date_to = ?, time_text = ?, venue = ?,
                    category = ?, detail_url = ?, price_text = ?,
                    sender_name = ?, sender_note = ?,
                    status = 'pending',
                    updated_at = ?,
                    reviewed_at = CASE WHEN ? THEN NULL ELSE reviewed_at END,
                    reviewed_by = CASE WHEN ? THEN NULL ELSE reviewed_by END
                WHERE id = ?
                """,
                (
                    title,
                    date_from,
                    date_to,
                    time_text,
                    venue,
                    category,
                    detail_url,
                    price_text,
                    sender_name_v,
                    sender_note_v,
                    now,
                    1 if notify else 0,
                    1 if notify else 0,
                    int(existing["id"]),
                ),
            )
            return {
                "id": int(existing["id"]),
                "client_id": cid,
                "created": False,
                "notify": notify,
                "previous_status": prev_status,
            }

        cur = conn.execute(
            """
            INSERT INTO pending_events (
                agenda_id, client_id, title, date_from, date_to, time_text, venue,
                category, detail_url, price_text, sender_name, sender_note,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                agenda_id,
                cid,
                title,
                date_from,
                date_to,
                time_text,
                venue,
                category,
                detail_url,
                price_text,
                sender_name_v,
                sender_note_v,
                now,
                now,
            ),
        )
        return {
            "id": int(cur.lastrowid),
            "client_id": cid,
            "created": True,
            "notify": True,
            "previous_status": None,
        }


def set_pending_published_event(pending_id: int, event_id: Optional[int]) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE pending_events SET published_event_id = ? WHERE id = ?",
            (event_id, pending_id),
        )


def list_pending_events(
    agenda_id: Optional[int] = None,
    status: str = "pending",
) -> List[Dict[str, Any]]:
    with get_db() as conn:
        if agenda_id is None:
            rows = conn.execute(
                """
                SELECT p.*, a.slug AS agenda_slug, a.name AS agenda_name
                FROM pending_events p
                JOIN agendas a ON a.id = p.agenda_id
                WHERE p.status = ?
                ORDER BY p.created_at DESC, p.id DESC
                """,
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT p.*, a.slug AS agenda_slug, a.name AS agenda_name
                FROM pending_events p
                JOIN agendas a ON a.id = p.agenda_id
                WHERE p.agenda_id = ? AND p.status = ?
                ORDER BY p.created_at DESC, p.id DESC
                """,
                (agenda_id, status),
            ).fetchall()
        return [dict(r) for r in rows]


def count_pending_events() -> int:
    with get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM pending_events WHERE status = 'pending'"
        ).fetchone()
        return int(row["n"]) if row else 0


def get_pending_event(pending_id: int) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM pending_events WHERE id = ?", (pending_id,)
        ).fetchone()
        return dict(row) if row else None


def set_pending_status(
    pending_id: int,
    status: str,
    reviewed_by: Optional[int],
) -> Optional[Dict[str, Any]]:
    if status not in ("approved", "rejected", "pending"):
        raise ValueError("invalid status")
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM pending_events WHERE id = ?", (pending_id,)
        ).fetchone()
        if not row:
            return None
        conn.execute(
            """
            UPDATE pending_events
            SET status = ?, reviewed_at = ?, reviewed_by = ?
            WHERE id = ?
            """,
            (status, _now(), reviewed_by, pending_id),
        )
        return dict(row)

