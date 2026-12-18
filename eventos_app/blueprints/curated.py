"""Curated (private) agendas: public read, RSS, authenticated CRUD."""

from __future__ import annotations

from datetime import date, datetime
from email.utils import format_datetime
from itertools import groupby
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from eventos_app import db as dbmod
from eventos_app.auth import editor_required_for_agenda
from eventos_app.csrf import validate_csrf

bp = Blueprint("curated", __name__)

_VENUES = [
    "La Vía Láctea",
    "Filmoteca de Zaragoza",
    "El Corazón Verde",
    "Moliner 7",
    "Sala Oasis Club",
    "La Lata de Bombillas",
    "Rock & Blues Café",
    "Sala Creedence",
    "Belushi Club de Comedia",
    "El Refugio del Crápula",
    "El Sótano Mágico",
    "Teatro de las Esquinas",
    "Teatro Principal",
    "Teatro del Mercado",
    "Auditorio de Zaragoza",
    "La Campana Underground",
    "El Jardín de las Artes",
]
_CATEGORIES = [
    "Teatro",
    "Comedia",
    "Conciertos",
    "Cine",
    "Danza",
    "Musical",
    "Ópera",
    "Espectáculos",
]


def require_curated_agenda(slug: str) -> dict:
    agenda = dbmod.get_agenda_by_slug(slug)
    if not agenda or agenda["kind"] != "curated":
        abort(404)
    return agenda


def _parse_iso(s: str) -> Optional[date]:
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def events_for_public(agenda_id: int) -> List[Dict[str, Any]]:
    rows = dbmod.list_curated_events(agenda_id)
    out = []
    for r in rows:
        df = _parse_iso(r["date_from"])
        dt = _parse_iso(r["date_to"] or r["date_from"])
        if not df or not dt:
            continue
        out.append(
            {
                "id": r["id"],
                "title": r["title"],
                "date_from": df,
                "date_to": dt,
                "time_text": r.get("time_text") or "",
                "venue": r.get("venue") or "",
                "category": r.get("category") or "",
                "detail_url": r.get("detail_url") or "",
                "price_text": r.get("price_text") or "",
            }
        )
    return out


def group_by_day(events: List[Dict[str, Any]]):
    return [(d, list(g)) for d, g in groupby(events, key=lambda e: e["date_from"])]


def render_public(slug: str, agenda: dict):
    events = events_for_public(int(agenda["id"]))
    today = date.today()
    upcoming = [e for e in events if e["date_to"] >= today]
    return render_template(
        "curated/public.html",
        agenda=agenda,
        agenda_slug=slug,
        events=upcoming,
        events_by_day=group_by_day(upcoming),
        can_edit=bool(
            g.get("user")
            and dbmod.user_can_edit_agenda(int(g.user["id"]), int(agenda["id"]))
        ),
    )


@bp.get("/<slug>/rss.xml")
def rss(slug: str):
    agenda = require_curated_agenda(slug)
    events = events_for_public(int(agenda["id"]))
    today = date.today()
    upcoming = [e for e in events if e["date_to"] >= today][:100]
    base = request.url_root.rstrip("/")
    link = f"{base}/{slug}/"
    items = []
    for e in upcoming:
        title = escape(e["title"])
        desc_parts = [p for p in (e.get("venue"), e.get("time_text"), e.get("price_text"), e.get("category")) if p]
        desc = escape(" · ".join(desc_parts))
        pub = datetime.combine(e["date_from"], datetime.min.time())
        item_link = escape(e["detail_url"] or link)
        items.append(
            f"<item><title>{title}</title><link>{item_link}</link>"
            f"<description>{desc}</description>"
            f"<pubDate>{format_datetime(pub)}</pubDate>"
            f"<guid isPermaLink=\"false\">{slug}-{e['id']}</guid></item>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel>'
        f"<title>{escape(agenda['name'])} — Agenda</title>"
        f"<link>{escape(link)}</link>"
        f"<description>Eventos de {escape(agenda['name'])}</description>"
        + "".join(items)
        + "</channel></rss>"
    )
    return Response(body, mimetype="application/rss+xml; charset=utf-8")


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


@bp.get("/<slug>/editar/")
@editor_required_for_agenda
def edit_list(slug: str, agenda: dict):
    events = dbmod.list_curated_events(int(agenda["id"]))
    return render_template(
        "curated/edit_list.html",
        agenda=agenda,
        agenda_slug=slug,
        events=events,
        venues=_VENUES,
        categories=_CATEGORIES,
    )


@bp.route("/<slug>/editar/nuevo", methods=["GET", "POST"])
@editor_required_for_agenda
def edit_new(slug: str, agenda: dict):
    if request.method == "POST":
        validate_csrf()
        data = _form_event_data()
        err = _valid_event(data)
        if err:
            flash(err, "error")
        else:
            dbmod.create_event(int(agenda["id"]), data, int(g.user["id"]))
            flash("Evento creado.", "ok")
            return redirect(url_for("curated.edit_list", slug=slug))
    return render_template(
        "curated/edit_form.html",
        agenda=agenda,
        agenda_slug=slug,
        event=None,
        venues=_VENUES,
        categories=_CATEGORIES,
    )


@bp.route("/<slug>/editar/<int:event_id>", methods=["GET", "POST"])
@editor_required_for_agenda
def edit_one(slug: str, event_id: int, agenda: dict):
    ev = dbmod.get_event(event_id)
    if not ev or int(ev["agenda_id"]) != int(agenda["id"]):
        abort(404)
    if request.method == "POST":
        validate_csrf()
        data = _form_event_data()
        err = _valid_event(data)
        if err:
            flash(err, "error")
        else:
            dbmod.update_event(event_id, data)
            flash("Evento actualizado.", "ok")
            return redirect(url_for("curated.edit_list", slug=slug))
    return render_template(
        "curated/edit_form.html",
        agenda=agenda,
        agenda_slug=slug,
        event=ev,
        venues=_VENUES,
        categories=_CATEGORIES,
    )


@bp.post("/<slug>/editar/<int:event_id>/borrar")
@editor_required_for_agenda
def edit_delete(slug: str, event_id: int, agenda: dict):
    validate_csrf()
    ev = dbmod.get_event(event_id)
    if not ev or int(ev["agenda_id"]) != int(agenda["id"]):
        abort(404)
    dbmod.delete_event(event_id)
    flash("Evento eliminado.", "ok")
    return redirect(url_for("curated.edit_list", slug=slug))
