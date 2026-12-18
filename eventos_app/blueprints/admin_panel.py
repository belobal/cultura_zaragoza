"""Superadmin: agendas, users, memberships."""

from __future__ import annotations

import re

from flask import Blueprint, flash, redirect, render_template, request, url_for

from eventos_app import db as dbmod
from eventos_app.auth import superadmin_required
from eventos_app.csrf import validate_csrf

bp = Blueprint("admin_panel", __name__, url_prefix="/admin")


@bp.after_request
def _no_store(response):
    """Avoid stale admin lists after create/update (browser bfcache / GET cache)."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


def _redirect_admin(*args, **kwargs):
    return redirect(*args, code=303, **kwargs)


_RESERVED_SLUGS = {
    "admin",
    "login",
    "logout",
    "healthz",
    "static",
    "favicon.ico",
    "favicon.png",
    "manifest.webmanifest",
    "sw.js",
}


def _slug_ok(slug: str) -> bool:
    if slug in _RESERVED_SLUGS:
        return False
    return bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug or ""))


@bp.get("/")
@superadmin_required
def index():
    return render_template(
        "admin/index.html",
        agendas=dbmod.list_agendas(active_only=False),
        users=dbmod.list_users(),
    )


@bp.route("/agendas/nueva", methods=["GET", "POST"])
@superadmin_required
def agenda_new():
    if request.method == "POST":
        validate_csrf()
        slug = (request.form.get("slug") or "").strip().lower()
        name = (request.form.get("name") or "").strip()
        kind = (request.form.get("kind") or "curated").strip()
        scraper_package = (request.form.get("scraper_package") or "").strip() or None
        notify_email = (request.form.get("notify_email") or "").strip() or None
        if slug in _RESERVED_SLUGS:
            flash("Ese slug está reservado.", "error")
        elif not _slug_ok(slug):
            flash("Slug inválido (solo a-z, 0-9 y guiones).", "error")
        elif not name:
            flash("El nombre es obligatorio.", "error")
        elif kind not in ("scraper", "curated"):
            flash("Tipo de agenda inválido.", "error")
        elif dbmod.get_agenda_by_slug(slug, active_only=False):
            flash("Ya existe una agenda con ese slug.", "error")
        else:
            if kind == "scraper" and not scraper_package:
                scraper_package = f"scraper.{slug}"
            dbmod.create_agenda(slug, name, kind, scraper_package, notify_email)
            flash(f"Agenda «{slug}» creada.", "ok")
            return _redirect_admin(url_for("admin_panel.index"))
    return render_template("admin/agenda_form.html", agenda=None)


@bp.route("/agendas/<int:agenda_id>", methods=["GET", "POST"])
@superadmin_required
def agenda_edit(agenda_id: int):
    agenda = dbmod.get_agenda_by_id(agenda_id)
        if not agenda:
        flash("Agenda no encontrada.", "error")
        return _redirect_admin(url_for("admin_panel.index"))
    if request.method == "POST":
        validate_csrf()
        action = request.form.get("action") or "save"
        if action == "add_member":
            email = (request.form.get("member_email") or "").strip().lower()
            role = (request.form.get("member_role") or "editor").strip()
            user = dbmod.get_user_by_email(email)
            if not user:
                flash("Usuario no encontrado (créalo antes).", "error")
            elif role not in ("editor", "admin_agenda"):
                flash("Rol inválido.", "error")
            else:
                dbmod.add_member(agenda_id, int(user["id"]), role)
                flash("Miembro añadido.", "ok")
            return _redirect_admin(url_for("admin_panel.agenda_edit", agenda_id=agenda_id))
        if action == "remove_member":
            uid = int(request.form.get("user_id") or 0)
            dbmod.remove_member(agenda_id, uid)
            flash("Miembro eliminado.", "ok")
            return _redirect_admin(url_for("admin_panel.agenda_edit", agenda_id=agenda_id))
        name = (request.form.get("name") or "").strip()
        notify_email = (request.form.get("notify_email") or "").strip() or None
        active = 1 if request.form.get("active") == "1" else 0
        scraper_package = (request.form.get("scraper_package") or "").strip() or None
        dbmod.update_agenda(
            agenda_id,
            name=name or agenda["name"],
            notify_email=notify_email,
            active=active,
            scraper_package=scraper_package,
        )
        flash("Agenda actualizada.", "ok")
        return _redirect_admin(url_for("admin_panel.agenda_edit", agenda_id=agenda_id))
    members = dbmod.list_members(agenda_id)
    return render_template(
        "admin/agenda_form.html",
        agenda=agenda,
        members=members,
        users=dbmod.list_users(),
    )


@bp.route("/users/nuevo", methods=["GET", "POST"])
@superadmin_required
def user_new():
    if request.method == "POST":
        validate_csrf()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        is_superadmin = request.form.get("is_superadmin") == "1"
        if not email or "@" not in email:
            flash("Email inválido.", "error")
        elif len(password) < 8:
            flash("La contraseña debe tener al menos 8 caracteres.", "error")
        elif dbmod.get_user_by_email(email):
            flash("Ese email ya existe.", "error")
        else:
            dbmod.create_user(email, password, is_superadmin=is_superadmin)
            flash("Usuario creado.", "ok")
            return _redirect_admin(url_for("admin_panel.index"))
    return render_template("admin/user_form.html")
