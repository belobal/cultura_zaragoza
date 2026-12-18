"""Minimal CSRF token helpers (session-based)."""

from __future__ import annotations

import secrets

from flask import abort, session


def ensure_csrf_token() -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def validate_csrf() -> None:
    expected = session.get("_csrf")
    from flask import request

    got = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not got and request.is_json:
        body = request.get_json(silent=True) or {}
        if isinstance(body, dict):
            got = body.get("csrf_token")
    if not expected or not got or not secrets.compare_digest(str(expected), str(got)):
        abort(400, description="CSRF token missing or invalid")
