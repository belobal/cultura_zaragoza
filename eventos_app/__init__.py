"""Multi-agenda Flask application factory."""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

from flask import Flask, g

from eventos_app import db as dbmod
from eventos_app.auth import load_current_user
from eventos_app.blueprints import admin_panel, auth_routes, city, curated, root
from eventos_app.city_core import _code_updated_at, _fmt_long_es, _fmt_mmm_dd_yyyy
from eventos_app.csrf import ensure_csrf_token
from eventos_app.extensions import db, migrate

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Load KEY=VALUE from .env into os.environ without overwriting existing vars."""
    if not path.is_file():
        return
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


def _sqlite_uri() -> str:
    path = dbmod.db_path().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Absolute path for SQLite URI (4 slashes after sqlite: when absolute).
    return "sqlite:///" + str(path)


def create_app() -> Flask:
    _load_dotenv(ROOT / ".env")
    # Disk scraper caches default to 6h unless overridden in the environment.
    from scraper.cache_policy import DEFAULT_DISK_TTL_SECONDS

    os.environ.setdefault("EVENT_CACHE_TTL_SECONDS", str(DEFAULT_DISK_TTL_SECONDS))

    app = Flask(
        __name__,
        template_folder=str(ROOT / "templates"),
        static_folder=str(ROOT / "static"),
        static_url_path="/static",
    )
    app.url_map.strict_slashes = False
    app.secret_key = os.environ.get("SECRET_KEY") or "dev-change-me-eventos-elebe"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)
    app.config["SQLALCHEMY_DATABASE_URI"] = _sqlite_uri()
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    db.init_app(app)
    migrate.init_app(app, db)

    # Import models so Alembic / metadata see them.
    import eventos_app.models  # noqa: F401

    code_updated_at = _code_updated_at(ROOT)

    @app.context_processor
    def _inject_globals():
        return {
            "code_updated_at": code_updated_at,
            "current_user": g.get("user"),
            "csrf_token": ensure_csrf_token(),
            "contribute_enabled": dbmod.contribute_feature_enabled(),
        }

    @app.template_filter("fmt_mmm_dd_yyyy")
    def _fmt_mmm_dd_yyyy_jinja(d):
        if d is None:
            return ""
        if isinstance(d, date):
            return _fmt_mmm_dd_yyyy(d)
        return str(d)

    @app.template_filter("fmt_long_es")
    def _fmt_long_es_jinja(d):
        if d is None:
            return ""
        if isinstance(d, date):
            return _fmt_long_es(d)
        return str(d)

    @app.before_request
    def _load_user():
        load_current_user()

    app.register_blueprint(root.bp)
    app.register_blueprint(auth_routes.bp)
    app.register_blueprint(admin_panel.bp)
    app.register_blueprint(curated.bp)
    app.register_blueprint(city.bp)

    # Seed defaults after migrations have been applied (see flask db upgrade).
    # Safe to call on every boot: seed is idempotent.
    with app.app_context():
        dbmod.seed_db()

    # Warm Zaragoza scrapers in background (same behaviour as before).
    city.start_warm_cache()

    return app
