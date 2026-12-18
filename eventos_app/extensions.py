"""Shared Flask extensions (SQLAlchemy + Migrate), optional at runtime.

The app must boot even if flask-sqlalchemy / flask-migrate are not installed
yet (e.g. cron git pull without pip install). Schema bootstrap then falls back
to eventos_app.db.init_db() raw SQLite DDL.
"""

from __future__ import annotations

from typing import Any, Optional

MIGRATE_AVAILABLE = False
db: Any = None
migrate: Any = None

try:
    from flask_migrate import Migrate
    from flask_sqlalchemy import SQLAlchemy

    db = SQLAlchemy()
    migrate = Migrate()
    MIGRATE_AVAILABLE = True
except ImportError:
    pass
