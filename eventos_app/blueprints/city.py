"""City scraper agendas: /<slug>/, /m, api, export, cache json."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_from_directory,
)

from eventos_app import db as dbmod
from eventos_app.city_core import (
    _available_categories,
    _available_venues_for_select,
    _build_agenda_html,
    _build_export_meta,
    _events_export_payload,
    _events_map_points,
    _filter_events,
    _group_events_by_day,
    _load_all_sources_parallel,
    _maybe_set_events_cache,
    _parse_filters,
    _selected_category_for_ui,
    _selected_venue_for_ui,
    _with_venue_coords,
    _coerce_event_dates,
    get_events_cached,
)
from scraper.cache_policy import force_cache_refresh

bp = Blueprint("city", __name__)


def _require_scraper_agenda(slug: str) -> dict:
    agenda = dbmod.get_agenda_by_slug(slug)
    if not agenda or agenda["kind"] != "scraper":
        abort(404)
    return agenda


def _get_agenda_or_404(slug: str) -> dict:
    agenda = dbmod.get_agenda_by_slug(slug)
    if not agenda:
        abort(404)
    return agenda


class _Args:
    """Shim for mobile default-date args."""

    def __init__(self, args: dict):
        self._args = args

    def get(self, key, default=None):
        vals = self._args.get(key)
        if not vals:
            return default
        return vals[0] if isinstance(vals, list) else vals

    def getlist(self, key):
        vals = self._args.get(key)
        if not vals:
            return []
        if isinstance(vals, list):
            return vals
        return [vals]


@bp.get("/<slug>/")
def index(slug: str):
    agenda = _get_agenda_or_404(slug)
    if agenda["kind"] == "curated":
        from eventos_app.blueprints.curated import render_public

        return render_public(slug, agenda)
    if agenda["kind"] != "scraper":
        abort(404)
    parsed = _parse_filters(request.args)
    all_events = get_events_cached()
    events = _filter_events(all_events, parsed)
    events = _with_venue_coords(events)
    events_by_day = _group_events_by_day(
        events, range_from=parsed["date_from"], range_to=parsed["date_to"]
    )
    categories = _available_categories(all_events)
    venues_for_select = _available_venues_for_select(all_events)
    events_export = _events_export_payload(events)
    export_meta = _build_export_meta(parsed, categories, venues_for_select)
    map_points = _events_map_points(events)
    return render_template(
        "index.html",
        agenda_slug=slug,
        events=events,
        events_by_day=events_by_day,
        events_export=events_export,
        export_meta=export_meta,
        map_points=map_points,
        categories=categories,
        venues_for_select=venues_for_select,
        selected_category=parsed["category_slug"],
        date_from=parsed["date_from"],
        date_to=parsed["date_to"],
        q=parsed.get("q", ""),
        selected_venues=_selected_venue_for_ui(parsed["venue_slugs"]),
        include_centros_civicos=bool(parsed.get("include_centros_civicos")),
    )


@bp.get("/<slug>/m")
def mobile(slug: str):
    _require_scraper_agenda(slug)
    args = request.args.to_dict(flat=False)
    if "date_from" not in request.args and "date_to" not in request.args:
        today = date.today()
        args = dict(args)
        args["date_from"] = [today.isoformat()]
        args["date_to"] = [(today + timedelta(days=6)).isoformat()]
    parsed = _parse_filters(_Args(args))
    all_events = get_events_cached()
    events = _filter_events(all_events, parsed)
    categories = _available_categories(all_events)
    venues_for_select = _available_venues_for_select(all_events)
    events_by_day = _group_events_by_day(
        events, range_from=parsed["date_from"], range_to=parsed["date_to"]
    )
    span_days = (parsed["date_to"] - parsed["date_from"]).days + 1
    week_days = []
    if span_days <= 14:
        week_days = [
            parsed["date_from"] + timedelta(days=i) for i in range(span_days)
        ]
    days_with_events = {d for d, _ in events_by_day}
    return render_template(
        "mobile.html",
        agenda_slug=slug,
        events=events,
        events_by_day=events_by_day,
        categories=categories,
        venues_for_select=venues_for_select,
        selected_categories=_selected_category_for_ui(parsed["category_slugs"]),
        selected_venues=_selected_venue_for_ui(parsed["venue_slugs"]),
        date_from=parsed["date_from"],
        date_to=parsed["date_to"],
        week_days=week_days,
        days_with_events=days_with_events,
        include_centros_civicos=bool(parsed.get("include_centros_civicos")),
        q=parsed.get("q", ""),
    )


@bp.get("/<slug>/api/events")
def api_events(slug: str):
    _require_scraper_agenda(slug)
    all_events = get_events_cached()
    events = _filter_events(all_events, request.args)
    events = _with_venue_coords(events)
    payload = [
        {
            "title": e["title"],
            "category": e["category"],
            "category_slug": e.get("category_slug"),
            "source": e.get("source"),
            "venue": e.get("venue"),
            "venue_slug": e.get("venue_slug"),
            "venue_lat": e.get("venue_lat"),
            "venue_lon": e.get("venue_lon"),
            "date_from": e["date_from"].isoformat(),
            "date_to": e["date_to"].isoformat(),
            "detail_url": e["detail_url"],
            "time_text": (e.get("time_text") or "").strip() or None,
            "price_text": e.get("price_text"),
        }
        for e in events
    ]
    return jsonify(payload)


@bp.get("/<slug>/api/meta")
def api_meta(slug: str):
    _require_scraper_agenda(slug)
    all_events = get_events_cached()
    today = date.today()
    week_to = today + timedelta(days=6)
    return jsonify(
        {
            "categories": _available_categories(all_events),
            "venues": _available_venues_for_select(all_events),
            "week": {
                "date_from": today.isoformat(),
                "date_to": week_to.isoformat(),
            },
        }
    )


@bp.post("/<slug>/export/html")
def export_html(slug: str):
    _require_scraper_agenda(slug)
    data = request.get_json(silent=True) or {}
    events = data.get("events")
    meta = data.get("meta")
    if not isinstance(events, list) or not isinstance(meta, dict):
        return jsonify({"ok": False, "error": "invalid_payload"}), 400
    if len(events) > 500:
        return jsonify({"ok": False, "error": "too_many_events"}), 400
    required_meta = ("date_from", "date_to", "category", "venues")
    if not all(k in meta for k in required_meta):
        return jsonify({"ok": False, "error": "invalid_meta"}), 400
    for ev in events:
        if not isinstance(ev, dict) or "date_from" not in ev or "date_to" not in ev:
            return jsonify({"ok": False, "error": "invalid_event"}), 400
    try:
        html = _build_agenda_html(meta, events)
    except (ValueError, TypeError, KeyError):
        return jsonify({"ok": False, "error": "build_failed"}), 400
    return Response(
        html,
        mimetype="text/html; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=agenda-{slug}.html",
            "Cache-Control": "no-store",
        },
    )


@bp.get("/<slug>/json")
@bp.get("/<slug>/json/")
def cache_json_index(slug: str):
    _require_scraper_agenda(slug)
    cache_dir = Path(current_app.root_path).parent / "cache"
    caches = []
    if cache_dir.is_dir():
        for path in sorted(cache_dir.glob("*.json")):
            try:
                st = path.stat()
                entry = {
                    "name": path.name,
                    "url": f"/{slug}/json/{path.name}",
                    "bytes": st.st_size,
                    "mtime": datetime.utcfromtimestamp(st.st_mtime).isoformat() + "Z",
                }
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(payload, dict):
                        events = payload.get("events")
                        if isinstance(events, list):
                            entry["events"] = len(events)
                        if payload.get("fetched_at"):
                            entry["fetched_at"] = payload.get("fetched_at")
                        if payload.get("schema_version") is not None:
                            entry["schema_version"] = payload.get("schema_version")
                        if isinstance(payload.get("coords"), dict):
                            entry["coords"] = len(payload["coords"])
                    elif isinstance(payload, list):
                        entry["items"] = len(payload)
                except Exception:
                    entry["parse_error"] = True
                caches.append(entry)
            except OSError:
                continue
    return jsonify({"caches": caches})


@bp.get("/<slug>/json/<name>")
def cache_json_file(slug: str, name: str):
    _require_scraper_agenda(slug)
    cache_dir = Path(current_app.root_path).parent / "cache"
    safe = Path(name).name
    if safe != name or not safe.endswith(".json") or "/" in name or "\\" in name:
        return jsonify({"ok": False, "error": "invalid_name"}), 400
    path = cache_dir / safe
    if not path.is_file() or not path.resolve().is_relative_to(cache_dir.resolve()):
        return jsonify({"ok": False, "error": "not_found"}), 404
    return send_from_directory(
        cache_dir,
        safe,
        mimetype="application/json",
        max_age=0,
    )


def start_warm_cache() -> None:
    def _warm() -> None:
        try:
            fast_events = _load_all_sources_parallel()
            if fast_events:
                for e in fast_events:
                    _coerce_event_dates(e)
                _maybe_set_events_cache(fast_events)
            with force_cache_refresh():
                events = _load_all_sources_parallel()
            for e in events:
                _coerce_event_dates(e)
            _maybe_set_events_cache(events)
        except Exception:
            pass

    threading.Thread(target=_warm, daemon=True, name="warm-events-cache").start()
