"""Superadmin: agendas, users, memberships."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, Optional

from flask import Blueprint, flash, redirect, render_template, request, url_for

from eventos_app import db as dbmod
from eventos_app.auth import superadmin_required
from eventos_app.blueprints.curated import _CATEGORIES, _VENUES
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
        pending_count=dbmod.count_pending_events(),
        published_count=dbmod.count_published_contribution_events(),
    )


@bp.get("/propuestas/")
@superadmin_required
def proposals():
    pending = dbmod.list_pending_events(status="pending")
    return render_template(
        "admin/proposals.html",
        pending=pending,
    )


@bp.post("/propuestas/<int:pending_id>/aprobar")
@superadmin_required
def proposal_approve(pending_id: int):
    validate_csrf()
    from flask import g

    row = dbmod.get_pending_event(pending_id)
    if not row or row.get("status") != "pending":
        flash("Propuesta no encontrada o ya revisada.", "error")
        return _redirect_admin(url_for("admin_panel.proposals"))
    payload = {
        "title": row["title"],
        "date_from": row["date_from"],
        "date_to": row["date_to"],
        "time_text": row.get("time_text") or "",
        "venue": row.get("venue") or "",
        "category": row.get("category") or "",
        "detail_url": row.get("detail_url") or "",
        "price_text": row.get("price_text") or "",
    }
    published_id = row.get("published_event_id")
    if published_id:
        dbmod.update_event(int(published_id), payload)
        event_id = int(published_id)
    else:
        event_id = dbmod.create_event(
            int(row["agenda_id"]),
            payload,
            created_by=int(g.user["id"]) if g.get("user") else None,
        )
        dbmod.set_pending_published_event(pending_id, event_id)
    dbmod.set_pending_status(pending_id, "approved", int(g.user["id"]))
    flash("Evento aprobado y publicado en la agenda.", "ok")
    return _redirect_admin(url_for("admin_panel.proposals"))


@bp.post("/propuestas/<int:pending_id>/rechazar")
@superadmin_required
def proposal_reject(pending_id: int):
    validate_csrf()
    from flask import g

    row = dbmod.get_pending_event(pending_id)
    if not row or row.get("status") != "pending":
        flash("Propuesta no encontrada o ya revisada.", "error")
        return _redirect_admin(url_for("admin_panel.proposals"))
    dbmod.set_pending_status(pending_id, "rejected", int(g.user["id"]))
    flash("Evento rechazado.", "ok")
    return _redirect_admin(url_for("admin_panel.proposals"))


def _parse_iso(raw: str) -> Optional[date]:
    try:
        return datetime.strptime((raw or "")[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _form_event_data() -> Dict[str, Any]:
    title = (request.form.get("title") or "").strip()
    date_from = (request.form.get("date_from") or "").strip()
    date_to = (request.form.get("date_to") or "").strip() or date_from
    return {
        "title": title,
        "date_from": date_from,
        "date_to": date_to,
        "time_text": (request.form.get("time_text") or "").strip(),
        "venue": (request.form.get("venue") or "").strip(),
        "category": (request.form.get("category") or "").strip(),
        "detail_url": (request.form.get("detail_url") or "").strip(),
        "price_text": (request.form.get("price_text") or "").strip(),
    }


def _valid_event(data: Dict[str, Any]) -> Optional[str]:
    if not data["title"]:
        return "El título es obligatorio."
    if not data["date_from"] or not _parse_iso(data["date_from"]):
        return "Fecha de inicio inválida (YYYY-MM-DD)."
    if data["date_to"] and not _parse_iso(data["date_to"]):
        return "Fecha de fin inválida (YYYY-MM-DD)."
    if not data["venue"]:
        return "El lugar es obligatorio."
    if not data["category"]:
        return "La categoría es obligatoria."
    return None


def _published_event_or_none(event_id: int) -> Optional[Dict[str, Any]]:
    ev = dbmod.get_event(event_id)
    if not ev:
        return None
    agenda = dbmod.get_agenda_by_id(int(ev["agenda_id"]))
    if not agenda or agenda.get("kind") != "scraper":
        return None
    ev["agenda_slug"] = agenda["slug"]
    ev["agenda_name"] = agenda["name"]
    pending = dbmod.get_pending_for_published_event(event_id)
    if pending:
        ev["pending_id"] = pending["id"]
        ev["sender_name"] = pending.get("sender_name")
        ev["sender_note"] = pending.get("sender_note")
    return ev


@bp.get("/aportaciones/")
@superadmin_required
def published_contributions():
    return render_template(
        "admin/published.html",
        events=dbmod.list_published_contribution_events(),
    )


@bp.route("/aportaciones/<int:event_id>", methods=["GET", "POST"])
@superadmin_required
def published_edit(event_id: int):
    ev = _published_event_or_none(event_id)
    if not ev:
        flash("Aportación publicada no encontrada.", "error")
        return _redirect_admin(url_for("admin_panel.published_contributions"))
    if request.method == "POST":
        validate_csrf()
        data = _form_event_data()
        err = _valid_event(data)
        if err:
            flash(err, "error")
            ev.update(data)
        else:
            dbmod.update_event(event_id, data)
            pending_id = ev.get("pending_id")
            if pending_id:
                dbmod.sync_pending_from_published_event(int(pending_id), data)
            flash("Aportación actualizada en la agenda.", "ok")
            return _redirect_admin(url_for("admin_panel.published_contributions"))
    return render_template(
        "admin/published_form.html",
        event=ev,
        venues=_VENUES,
        categories=_CATEGORIES,
    )


@bp.post("/aportaciones/<int:event_id>/borrar")
@superadmin_required
def published_delete(event_id: int):
    validate_csrf()
    from flask import g

    ev = _published_event_or_none(event_id)
    if not ev:
        flash("Aportación publicada no encontrada.", "error")
        return _redirect_admin(url_for("admin_panel.published_contributions"))
    pending_id = ev.get("pending_id")
    if pending_id:
        dbmod.set_pending_published_event(int(pending_id), None)
        dbmod.set_pending_status(
            int(pending_id),
            "rejected",
            int(g.user["id"]) if g.get("user") else None,
        )
    dbmod.delete_event(event_id)
    flash("Aportación retirada de la agenda.", "ok")
    return _redirect_admin(url_for("admin_panel.published_contributions"))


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
            flash("Ese identificador está reservado.", "error")
        elif not _slug_ok(slug):
            flash("Identificador inválido (solo a-z, 0-9 y guiones).", "error")
        elif not name:
            flash("El nombre es obligatorio.", "error")
        elif kind not in ("scraper", "curated"):
            flash("Tipo de agenda inválido.", "error")
        elif dbmod.get_agenda_by_slug(slug, active_only=False):
            flash("Ya existe una agenda con ese identificador.", "error")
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


def _smtp_page_context(**extra):
    from flask import g

    smtp = dbmod.get_smtp_settings()
    from eventos_app.mail import resolve_notify_email

    default_to = resolve_notify_email(None)
    if not default_to and g.get("user"):
        default_to = (g.user.get("email") or "").strip()
    ctx = {
        "smtp": smtp,
        "password_set": bool((smtp.get("smtp_password") or "").strip()),
        "test_to": default_to,
    }
    ctx.update(extra)
    return ctx


@bp.route("/smtp/", methods=["GET", "POST"])
@superadmin_required
def smtp_settings():
    if request.method == "POST":
        validate_csrf()
        port_raw = (request.form.get("smtp_port") or "587").strip() or "587"
        try:
            port = int(port_raw)
            if port < 1 or port > 65535:
                raise ValueError("port")
        except ValueError:
            flash("Puerto SMTP inválido.", "error")
            return render_template("admin/smtp.html", **_smtp_page_context())
        dbmod.update_smtp_settings(
            {
                "smtp_host": (request.form.get("smtp_host") or "").strip(),
                "smtp_port": str(port),
                "smtp_user": (request.form.get("smtp_user") or "").strip(),
                "smtp_password": request.form.get("smtp_password") or "",
                "smtp_from": (request.form.get("smtp_from") or "").strip(),
                "smtp_tls": "1" if request.form.get("smtp_tls") == "1" else "0",
                "smtp_ssl": "1" if request.form.get("smtp_ssl") == "1" else "0",
            },
            keep_password_if_blank=True,
        )
        flash("Ajustes SMTP guardados.", "ok")
        return _redirect_admin(url_for("admin_panel.smtp_settings"))

    return render_template("admin/smtp.html", **_smtp_page_context())


@bp.post("/smtp/probar")
@superadmin_required
def smtp_test():
    validate_csrf()
    from eventos_app.mail import send_email_result

    to_addr = (request.form.get("test_to") or "").strip()
    if not to_addr or "@" not in to_addr:
        flash("Indica un email de destino válido para la prueba.", "error")
        return render_template(
            "admin/smtp.html", **_smtp_page_context(test_to=to_addr)
        )

    smtp = dbmod.get_smtp_settings()
    if not (smtp.get("smtp_host") or "").strip():
        flash("Configura y guarda el host SMTP antes de probar.", "error")
        return render_template(
            "admin/smtp.html", **_smtp_page_context(test_to=to_addr)
        )

    ok, err = send_email_result(
        [to_addr],
        "[Eventos] Prueba SMTP",
        "Hola,\n\nEsto es una prueba desde el panel de administración.\n"
        "Si lo recibes, la configuración SMTP funciona.\n",
    )
    if ok:
        flash(f"Correo de prueba enviado a {to_addr}.", "ok")
    else:
        flash(
            "No se pudo enviar"
            + (f": {err}" if err else ". Revisa host/usuario/contraseña."),
            "error",
        )
    # Render (no redirect) so the banner is always visible in the same response.
    return render_template(
        "admin/smtp.html", **_smtp_page_context(test_to=to_addr)
    )
