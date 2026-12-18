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

CREATE INDEX IF NOT EXISTS idx_events_agenda_date ON events(agenda_id, date_from);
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
    with get_db() as conn:
        conn.executescript(_SCHEMA)
    _seed()


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _seed() -> None:
    with get_db() as conn:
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
