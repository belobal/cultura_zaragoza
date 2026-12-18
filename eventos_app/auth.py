"""Session auth helpers for editors and superadmins."""

from __future__ import annotations

from functools import wraps
from typing import Any, Callable, Optional

from flask import flash, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash

from eventos_app import db as dbmod


def load_current_user() -> None:
    g.user = None
    uid = session.get("user_id")
    if uid:
        g.user = dbmod.get_user_by_id(int(uid))


def login_user(user: dict) -> None:
    session.clear()
    session["user_id"] = int(user["id"])
    session.permanent = True


def logout_user() -> None:
    session.clear()


def attempt_login(email: str, password: str) -> Optional[dict]:
    user = dbmod.get_user_by_email(email)
    if not user:
        return None
    if not check_password_hash(user["password_hash"], password):
        return None
    return user


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            flash("Inicia sesión para continuar.", "error")
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def superadmin_required(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = g.get("user")
        if user is None:
            flash("Inicia sesión para continuar.", "error")
            return redirect(url_for("auth.login", next=request.path))
        if not user.get("is_superadmin"):
            flash("Se requieren permisos de administrador.", "error")
            return redirect(url_for("root.redirect_home"))
        return view(*args, **kwargs)

    return wrapped


def editor_required_for_agenda(view: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view)
    def wrapped(slug: str, *args, **kwargs):
        user = g.get("user")
        if user is None:
            flash("Inicia sesión para editar esta agenda.", "error")
            return redirect(url_for("auth.login", next=request.path))
        agenda = dbmod.get_agenda_by_slug(slug)
        if not agenda or agenda["kind"] != "curated":
            flash("Agenda no encontrada.", "error")
            return redirect(url_for("root.redirect_home"))
        if not dbmod.user_can_edit_agenda(int(user["id"]), int(agenda["id"])):
            flash("No tienes permiso de edición en esta agenda.", "error")
            return redirect(url_for("curated.public_index", slug=slug))
        return view(slug, *args, agenda=agenda, **kwargs)

    return wrapped
