import calendar
import json
import os
import re
import threading
import time
import _strptime  # noqa: F401 — init before threaded scrapers call datetime.strptime
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any, Callable, DefaultDict, Dict, List, Optional, Tuple

# Ensure _strptime is fully initialized on the main thread (avoids race under ThreadPoolExecutor).
datetime.strptime("2000-01-01", "%Y-%m-%d")

from flask import Flask, Response, jsonify, render_template, request, send_from_directory

from scraper.conciertos_club import get_events as get_conciertos_club_events
from scraper.creedence import get_events as get_creedence_events
from scraper.geocode import get_venue_coords
from scraper.ibercaja_teatro_principal import get_events as get_ibercaja_teatro_principal_events
from scraper.lalata import get_events as get_lata_events
from scraper.belushi import get_events as get_belushi_events
from scraper.rockandbluescafe import get_events as get_rock_events
from scraper.elcrapula import get_events as get_elcrapula_events
from scraper.zaragoza_cultura import get_events as get_zaragoza_events
from scraper.aragonenvivo import get_events as get_aragonenvivo_events
from scraper.bomboyplatillo import get_events as get_bomboyplatillo_events
from scraper.foodtrucks import get_events as get_foodtrucks_events
from scraper.jardin_de_las_artes import get_events as get_jardin_de_las_artes_events
from scraper.fiestas_pilar import get_events as get_fiestas_pilar_events
from scraper.teatro_esquinas import get_events as get_teatro_esquinas_events
from scraper.sotano_magico import get_events as get_sotano_magico_events
from scraper.sala_oasis import get_events as get_sala_oasis_events
from scraper.la_campana_underground import get_events as get_la_campana_underground_events
from scraper.corazon_verde import get_events as get_corazon_verde_events
from scraper.eventos_curados import get_events as get_eventos_curados_events
from scraper.centros_civicos import get_events as get_centros_civicos_events
from scraper.cache_policy import force_cache_refresh


def _parse_code_updated_at(raw: str) -> Optional[datetime]:
    """Parse CODE_UPDATED_AT / BUILD_DATE into a naive local datetime."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        dt = None
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
            try:
                dt = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return None
    if dt.tzinfo is not None:
        try:
            from zoneinfo import ZoneInfo

            dt = dt.astimezone(ZoneInfo("Europe/Madrid"))
        except Exception:
            pass
        dt = dt.replace(tzinfo=None)
    return dt


def _git_last_commit_at(app_root: Path) -> Optional[datetime]:
    """Return the committer datetime of HEAD, or None if git is unavailable."""
    try:
        import subprocess

        out = subprocess.check_output(
            ["git", "-C", str(app_root), "log", "-1", "--format=%cI"],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        text = out.decode("utf-8", errors="replace").strip()
        if not text:
            return None
        return _parse_code_updated_at(text)
    except Exception:
        return None


def _code_updated_at(app_root: Path) -> Optional[datetime]:
    """
    Date shown in the footer.
    Prefer CODE_UPDATED_AT (or BUILD_DATE) — required on servers without git —
    then last git commit in development, then app.py mtime as last resort.
    """
    for key in ("CODE_UPDATED_AT", "BUILD_DATE"):
        parsed = _parse_code_updated_at(os.environ.get(key) or "")
        if parsed is not None:
            return parsed

    git_dt = _git_last_commit_at(app_root)
    if git_dt is not None:
        return git_dt

    try:
        return datetime.fromtimestamp((app_root / "app.py").stat().st_mtime)
    except OSError:
        return None


def create_app() -> Flask:
    app = Flask(__name__)
    app.url_map.strict_slashes = False
    app_root = Path(__file__).resolve().parent
    cache_dir = app_root / "cache"
    code_updated_at = _code_updated_at(app_root)

    @app.context_processor
    def _inject_code_updated_at():
        return {"code_updated_at": code_updated_at}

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

    @app.get("/favicon.png")
    def favicon_png():
        return send_from_directory(app_root, "favicon.png", mimetype="image/png")

    @app.get("/favicon.ico")
    def favicon_ico():
        # Many browsers request /favicon.ico by default.
        return send_from_directory(app_root, "favicon.png", mimetype="image/png")

    @app.get("/qr-eventosZaC.png")
    def qr_eventos_png():
        return send_from_directory(app_root, "qr-eventosZaC.png", mimetype="image/png")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/json")
    @app.get("/json/")
    def cache_json_index():
        """List on-disk scraper cache JSON files."""
        caches = []
        if cache_dir.is_dir():
            for path in sorted(cache_dir.glob("*.json")):
                try:
                    st = path.stat()
                    entry = {
                        "name": path.name,
                        "url": f"/json/{path.name}",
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

    @app.get("/json/<name>")
    def cache_json_file(name: str):
        """Serve one cache JSON file by name (e.g. /json/elcrapula_events.json)."""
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

    @app.get("/api/events")
    def api_events():
        all_events = get_events_cached()
        events = _filter_events(all_events, request.args)
        events = _with_venue_coords(events)
        # JSON-safe serialization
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

    @app.get("/api/meta")
    def api_meta():
        """Venues and categories for mobile filters (week horizon optional)."""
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

    @app.get("/m")
    def mobile():
        """Mobile app: cultural events for the next 7 days, filter by place and type."""
        args = request.args.to_dict(flat=False)
        # Default to one-week view unless dates are provided.
        if "date_from" not in request.args and "date_to" not in request.args:
            today = date.today()
            args = dict(args)
            args["date_from"] = [today.isoformat()]
            args["date_to"] = [(today + timedelta(days=6)).isoformat()]
        # Flatten MultiDict-like structure for _parse_filters helpers via a shim.
        class _Args:
            def get(self, key, default=None):
                vals = args.get(key)
                if not vals:
                    return default
                return vals[0] if isinstance(vals, list) else vals

            def getlist(self, key):
                vals = args.get(key)
                if not vals:
                    return []
                if isinstance(vals, list):
                    return vals
                return [vals]

        parsed = _parse_filters(_Args())
        all_events = get_events_cached()
        events = _filter_events(all_events, parsed)
        categories = _available_categories(all_events)
        venues_for_select = _available_venues_for_select(all_events)
        events_by_day = _group_events_by_day(
            events, range_from=parsed["date_from"], range_to=parsed["date_to"]
        )
        span_days = (parsed["date_to"] - parsed["date_from"]).days + 1
        # Day chips only for short ranges; long ranges still list events by day below.
        week_days = []
        if span_days <= 14:
            week_days = [
                parsed["date_from"] + timedelta(days=i) for i in range(span_days)
            ]
        days_with_events = {d for d, _ in events_by_day}
        return render_template(
            "mobile.html",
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

    @app.get("/manifest.webmanifest")
    def web_manifest():
        return send_from_directory(
            app_root / "static",
            "manifest.webmanifest",
            mimetype="application/manifest+json",
        )

    @app.get("/sw.js")
    def service_worker():
        resp = send_from_directory(
            app_root / "static",
            "sw.js",
            mimetype="application/javascript",
        )
        # Allow scope / for the service worker registered from root.
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.get("/.well-known/assetlinks.json")
    def asset_links():
        """Digital Asset Links for Android TWA / PWABuilder APK."""
        return send_from_directory(
            app_root / "static" / ".well-known",
            "assetlinks.json",
            mimetype="application/json",
        )

    @app.get("/")
    def index():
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

    @app.post("/export/html")
    def export_html():
        """Genera un HTML autocontenido con la selección enviada desde el navegador."""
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
                "Content-Disposition": "attachment; filename=agenda-zaragoza.html",
                "Cache-Control": "no-store",
            },
        )

    # Warm scrapers in background: disk first, then a full live refresh.
    def _warm_events_cache() -> None:
        global _EVENTS_CACHE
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

    threading.Thread(
        target=_warm_events_cache,
        daemon=True,
        name="warm-events-cache",
    ).start()

    return app


_EVENTS_CACHE = None
_EVENTS_CACHE_AT: Optional[float] = None
_EVENTS_CACHE_LOCK = threading.Lock()
_EVENTS_CACHE_REFRESHING = False
# Memory TTL: short so curated JSON edits (ZaC) show up soon. Expired hits
# still serve the last list immediately and refresh in the background
# (stale-while-revalidate), so page loads stay fast. Override with
# EVENTS_CACHE_TTL_SECONDS.
_EVENTS_CACHE_TTL_SECONDS = float(os.environ.get("EVENTS_CACHE_TTL_SECONDS", "300"))

# Parallel source fetch (override via env if needed).
_AGGREGATOR_MAX_WORKERS = int(os.environ.get("AGGREGATOR_MAX_WORKERS", "12"))
_AGGREGATOR_FETCH_TIMEOUT_SECONDS = float(
    os.environ.get("AGGREGATOR_FETCH_TIMEOUT_SECONDS", "120.0")
)

_MONTHS_ES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
_WEEKDAYS_ES = (
    "lunes",
    "martes",
    "miércoles",
    "jueves",
    "viernes",
    "sábado",
    "domingo",
)
_MMM_EN = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _fmt_mmm_dd_yyyy(d: date) -> str:
    """e.g. Apr 22 2026 (English 3-letter month, no comma)."""
    return f"{_MMM_EN[d.month - 1]} {d.day} {d.year}"


_VENUE_ALIASES = {
    # Mismo recinto con variantes según fuente
    "pabellon-de-deportes-principe-felipe": (
        "Pabellón Príncipe Felipe",
        "pabellon-principe-felipe",
    ),
    "pabellon-principe-felipe": (
        "Pabellón Príncipe Felipe",
        "pabellon-principe-felipe",
    ),
    # Auditorio (Princesa Leonor, Multiusos, Mozart, etc. = same complex)
    "auditorio-de-zaragoza": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "auditorio-de-zaragoza-princesa-leonor": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "auditorio-de-zaragoza-sala-multiusos": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "auditorio-de-zaragoza-sala-mozart": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "sala-multiusos-del-auditorio": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "sala-mozart-del-auditorio": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    "sala-mozart-auditorio": (
        "Auditorio de Zaragoza",
        "auditorio-de-zaragoza",
    ),
    # Sala López (alias con/sin tilde y slug histórico)
    "sala-lopez": (
        "Sala López",
        "sala-lopez-zaragoza",
    ),
    "sala-lopez-zaragoza": (
        "Sala López",
        "sala-lopez-zaragoza",
    ),
    # Sala Oasis (variantes entre fuentes)
    "sala-oasis-club": (
        "Sala Oasis Club",
        "sala-oasis-club-zaragoza",
    ),
    "oasis-club-teatro": (
        "Sala Oasis Club",
        "sala-oasis-club-zaragoza",
    ),
    "sala-oasis-club-zaragoza": (
        "Sala Oasis Club",
        "sala-oasis-club-zaragoza",
    ),
    "oasis-club-teatro-zaragoza": (
        "Sala Oasis Club",
        "sala-oasis-club-zaragoza",
    ),
    # Teatro Principal (fuentes con naming distinto)
    "teatro-principal": (
        "Teatro Principal",
        "teatro-principal-zaragoza",
    ),
    "teatro-principal-de-zaragoza": (
        "Teatro Principal",
        "teatro-principal-zaragoza",
    ),
    "teatro-principal-zaragoza": (
        "Teatro Principal",
        "teatro-principal-zaragoza",
    ),
    # Sala Creedence: slug distinto en web propia vs conciertos.club
    "sala-creedence": (
        "Sala Creedence",
        "sala-creedence-zaragoza",
    ),
    "sala-creedence-zaragoza": (
        "Sala Creedence",
        "sala-creedence-zaragoza",
    ),
    # Moliner 7 (Aragón en Vivo: Cafe&Copas; conciertos.club: Moliner 7)
    "moliner-7": (
        "Moliner 7",
        "moliner-7",
    ),
    "moliner-7-cafeycopas": (
        "Moliner 7",
        "moliner-7",
    ),
    "moliner-7-cafe-copas": (
        "Moliner 7",
        "moliner-7",
    ),
    "sala-moliner-7": (
        "Moliner 7",
        "moliner-7",
    ),
    "sala-moliner-7-cafeycopas": (
        "Moliner 7",
        "moliner-7",
    ),
    # El Corazón Verde (web propia vs conciertos.club)
    "el-corazon-verde": (
        "El Corazón Verde",
        "el-corazon-verde",
    ),
    "corazon-verde": (
        "El Corazón Verde",
        "el-corazon-verde",
    ),
    "el-corazon-verde-bar": (
        "El Corazón Verde",
        "el-corazon-verde",
    ),
    "bar-el-corazon-verde": (
        "El Corazón Verde",
        "el-corazon-verde",
    ),
    # La Vía Láctea (agenda curada / otras fuentes)
    "la-via-lactea": (
        "La Vía Láctea",
        "la-via-lactea",
    ),
    "espacio-la-via-lactea": (
        "La Vía Láctea",
        "la-via-lactea",
    ),
    "espacio-colectivo-la-via-lactea": (
        "La Vía Láctea",
        "la-via-lactea",
    ),
    "via-lactea": (
        "La Vía Láctea",
        "la-via-lactea",
    ),
    # Sala Circular — CDM Gran Vía (c/ Domingo Miral 15)
    "sala-circular": (
        "Sala Circular",
        "sala-circular",
    ),
    "sala-circular-cdm-gran-via": (
        "Sala Circular",
        "sala-circular",
    ),
    "sala-circular-cdm-gran-via-c-domingo-miral-15": (
        "Sala Circular",
        "sala-circular",
    ),
    "sala-circular-cdm-gran-via-c-domingo-miral-15-zaragoza": (
        "Sala Circular",
        "sala-circular",
    ),
    "cdm-gran-via": (
        "Sala Circular",
        "sala-circular",
    ),
    # Filmoteca de Zaragoza (Plaza San Carlos 4)
    "filmoteca-de-zaragoza": (
        "Filmoteca de Zaragoza",
        "filmoteca-de-zaragoza",
    ),
    "filmoteca-zaragoza": (
        "Filmoteca de Zaragoza",
        "filmoteca-de-zaragoza",
    ),
    "filmoteca": (
        "Filmoteca de Zaragoza",
        "filmoteca-de-zaragoza",
    ),
    # Rock & Blues Café (SweetCaroline / Aragón en Vivo / conciertos.club)
    "rock-y-blues-cafe": (
        "Rock & Blues Café",
        "rock-y-blues-cafe",
    ),
    "rock-y-blues": (
        "Rock & Blues Café",
        "rock-y-blues-cafe",
    ),
    "rock-and-blues-cafe": (
        "Rock & Blues Café",
        "rock-y-blues-cafe",
    ),
    "rock-blues-cafe": (
        "Rock & Blues Café",
        "rock-y-blues-cafe",
    ),
    # Jardín de Invierno (Pilar / Conciertos.Club)
    "jardin-de-invierno": (
        "Jardín de Invierno",
        "jardin-de-invierno",
    ),
    "jardin-de-invierno-parque-jose-antonio-labordeta": (
        "Jardín de Invierno",
        "jardin-de-invierno",
    ),
    # Belushi
    "belushi": (
        "Belushi Club de Comedia",
        "belushi-club-de-comedia",
    ),
    "belushi-club-de-comedia": (
        "Belushi Club de Comedia",
        "belushi-club-de-comedia",
    ),
    # Espacio Zity (Valdespartera)
    "espacio-zity": (
        "Espacio Zity",
        "espacio-zity",
    ),
    "espacio-zity-valdespartera": (
        "Espacio Zity",
        "espacio-zity",
    ),
    "espacio-zity-recinto-ferial-de-valdespartera": (
        "Espacio Zity",
        "espacio-zity",
    ),
    # Escenario Ámbar Fuente de Goya (Plaza del Pilar)
    "escenario-ambar-fuente-de-goya": (
        "Escenario Ámbar Fuente de Goya",
        "escenario-ambar-fuente-de-goya",
    ),
    "escenario-ambar---fuente-de-goya": (
        "Escenario Ámbar Fuente de Goya",
        "escenario-ambar-fuente-de-goya",
    ),
    "escenario-ambar-fuente-de-goya-plaza-del-pilar": (
        "Escenario Ámbar Fuente de Goya",
        "escenario-ambar-fuente-de-goya",
    ),
    # Plaza del Pilar / Ayuntamiento
    "plaza-del-pilar": (
        "Plaza del Pilar",
        "plaza-del-pilar",
    ),
    "ayuntamiento-de-zaragoza-plaza-del-pilar": (
        "Plaza del Pilar",
        "plaza-del-pilar",
    ),
    "oficina-de-turismo-plaza-del-pilar": (
        "Plaza del Pilar",
        "plaza-del-pilar",
    ),
    # Teatro del Mercado
    "teatro-del-mercado": (
        "Teatro del Mercado",
        "teatro-del-mercado",
    ),
    # Vincci Zentro
    "vincci-zaragoza-zentro": (
        "Vincci Zaragoza Zentro",
        "hotel-vincci-zaragoza-zentro",
    ),
    "hotel-vincci-zaragoza-zentro": (
        "Vincci Zaragoza Zentro",
        "hotel-vincci-zaragoza-zentro",
    ),
    # Recinto ferial / Zity
    "recinto-ferial-valdespartera": (
        "Espacio Zity",
        "espacio-zity",
    ),
    # Plaza Salamero / Escenario de Raíz
    "plaza-salamero": (
        "Plaza Salamero",
        "plaza-salamero",
    ),
    "escenario-de-raiz-plaza-salamero": (
        "Plaza Salamero",
        "plaza-salamero",
    ),
    # Estación del Norte
    "estacion-del-norte": (
        "Estación del Norte",
        "estacion-del-norte",
    ),
    "centro-civico-estacion-del-norte": (
        "Estación del Norte",
        "estacion-del-norte",
    ),
    # El Túnel — Centro de Artes Para Jóvenes (Oliver)
    "el-tunel-centro-de-artes-para-jovenes": (
        "El Túnel. Centro de Artes Para Jóvenes",
        "el-tunel-centro-de-artes-para-jovenes",
    ),
    "el-tunel": (
        "El Túnel. Centro de Artes Para Jóvenes",
        "el-tunel-centro-de-artes-para-jovenes",
    ),
    # El Sótano Mágico
    "el-sotano-magico": (
        "El Sótano Mágico",
        "el-sotano-magico",
    ),
    "sotano-magico": (
        "El Sótano Mágico",
        "el-sotano-magico",
    ),
}


# Valor de `?venue=` para filtrar todo el complejo (Mozart, Multiusos, Princesa Leonor, etc.).
AUDITORIO_ZARAGOZA_FILTER_SLUG = "auditorio-de-zaragoza"

# Singular/plural and source-specific concert labels → one filter type.
_CATEGORY_ALIASES = {
    "concierto": ("Conciertos", "conciertos-en-zaragoza"),
    "conciertos": ("Conciertos", "conciertos-en-zaragoza"),
}
_CONCIERTOS_SLUG = "conciertos-en-zaragoza"


def _canonicalize_category(event: dict) -> None:
    """Merge equivalent category labels and ensure source names map to artistic concept categories."""
    slug = (event.get("category_slug") or "").strip().lower()
    cat = (event.get("category") or "").strip().lower()
    vs = (event.get("venue_slug") or "").strip().lower()

    # Venue overrides (aggregators often mis-label Belushi / theaters).
    if "belushi" in vs:
        event["category"] = "Comedia"
        event["category_slug"] = "comedia"
        return

    if slug in _CATEGORY_ALIASES:
        event["category"], event["category_slug"] = _CATEGORY_ALIASES[slug]
        return
    if slug in ("teatro",) or cat in ("teatro",):
        event["category"] = "Teatro"
        event["category_slug"] = "teatro"
        return
    if slug in ("comedia", "humor") or cat in ("comedia", "humor"):
        event["category"] = "Comedia"
        event["category_slug"] = "comedia"
        return
    if slug in ("musical",) or cat in ("musical",):
        event["category"] = "Musical"
        event["category_slug"] = "musical"
        return
    if slug in ("opera", "ópera") or cat in ("opera", "ópera"):
        event["category"] = "Ópera"
        event["category_slug"] = "opera"
        return
    if slug in ("danza", "ballet") or cat in ("danza", "ballet"):
        event["category"] = "Danza"
        event["category_slug"] = "danza"
        return
    if slug in ("aragon-en-vivo", "bombo-y-platillo", "zaragozala"):
        # Theater venues from aggregators → Espectáculos; rest → Conciertos.
        if "teatro" in vs or "esquinas" in vs or "principal" in vs:
            event["category"] = "Espectáculos"
            event["category_slug"] = "espectaculos-en-zaragoza"
        else:
            event["category"] = "Conciertos"
            event["category_slug"] = _CONCIERTOS_SLUG
        return
    if slug in ("elcrapula", "zaragoza-cultura"):
        event["category"] = "Espectáculos"
        event["category_slug"] = "espectaculos-en-zaragoza"
        return
    if cat in ("concierto", "conciertos"):
        event["category"] = "Conciertos"
        event["category_slug"] = _CONCIERTOS_SLUG


def _normalize_category_filter_slugs(slugs: List[str]) -> List[str]:
    """Map legacy concert slugs to the canonical one used in filters."""
    if not slugs or slugs == ["all"]:
        return ["all"]
    out: List[str] = []
    for s in slugs:
        if s in _CATEGORY_ALIASES or s == "conciertos":
            s = _CONCIERTOS_SLUG
        if s and s not in out:
            out.append(s)
    return out or ["all"]


def _slug_is_auditorio_zaragoza(venue_slug: Optional[str]) -> bool:
    """True si la sala pertenece al Auditorio de Zaragoza (cualquier sala del recinto)."""
    vs = (venue_slug or "").strip().lower()
    if not vs:
        return False
    if vs.startswith("auditorio-de-zaragoza"):
        return True
    # Variantes de fuentes (p. ej. Conciertos.Club) sin el prefijo oficial
    return vs in {
        "sala-multiusos-del-auditorio",
        "sala-mozart-del-auditorio",
        "sala-mozart-auditorio",
    }


def _selected_venue_for_ui(venue_slugs: List[str]) -> List[str]:
    """Unifica slugs del auditorio para marcar la opción única del desplegable (multi-select)."""
    slugs = [s for s in (venue_slugs or []) if s and s != "all"]
    if not slugs:
        return ["all"]
    normalized: List[str] = []
    has_auditorio = any(_slug_is_auditorio_zaragoza(s) for s in slugs)
    if has_auditorio:
        normalized.append(AUDITORIO_ZARAGOZA_FILTER_SLUG)
    for s in slugs:
        if _slug_is_auditorio_zaragoza(s):
            continue
        if s not in normalized:
            normalized.append(s)
    return normalized


def _selected_category_for_ui(category_slugs: List[str]) -> List[str]:
    """Normalize category selection for multi-select UI."""
    slugs = _normalize_category_filter_slugs(
        [s for s in (category_slugs or []) if s and s != "all"]
    )
    return slugs if slugs and slugs != ["all"] else ["all"]


def _parse_multi_slugs(args, key: str) -> List[str]:
    """Parse repeated and/or comma-separated query values into slug list."""
    raw: List[str] = []
    if hasattr(args, "getlist"):
        raw = [v.strip() for v in args.getlist(key) if v and str(v).strip()]
    else:
        v = (args.get(key) or "").strip()
        raw = [v] if v else []
    out: List[str] = []
    for rv in raw:
        for part in str(rv).split(","):
            s = part.strip()
            if s:
                out.append(s)
    if not out or out == ["all"]:
        return ["all"]
    filtered = [s for s in out if s != "all"]
    return filtered or ["all"]


def _canonicalize_venue(event: dict):
    """Fill missing venue_slug and map known aliases to a canonical sala."""
    vs = (event.get("venue_slug") or "").strip()
    if not vs:
        venue = (event.get("venue") or "").strip()
        if venue:
            vs = _slugify_venue_label(venue)
            event["venue_slug"] = vs
    if not vs:
        return
    # Sources sometimes produce "escenario-ambar---fuente-de-goya"
    vs = re.sub(r"-{2,}", "-", vs).strip("-")
    event["venue_slug"] = vs
    target = _VENUE_ALIASES.get(vs)
    if not target and vs.startswith("sala-circular"):
        target = ("Sala Circular", "sala-circular")
    if not target:
        return
    event["venue"], event["venue_slug"] = target


def _slugify_venue_label(name: str) -> str:
    """Coherente con slugs de salas en scrapers (para tras limpiar el nombre)."""
    x = (name or "").lower().strip()
    repl = {
        "á": "a",
        "é": "e",
        "í": "i",
        "ó": "o",
        "ú": "u",
        "ñ": "n",
        " ": "-",
        "&": "y",
    }
    for k, v in repl.items():
        x = x.replace(k, v)
    x = re.sub(r"[^a-z0-9\-]", "", x)
    x = re.sub(r"-+", "-", x).strip("-")
    return x or "unknown"


def _shorten_category_display(e: dict) -> None:
    c = e.get("category")
    if not c or not isinstance(c, str):
        return
    short = re.sub(r"\s+en\s+Zaragoza\s*$", "", c.strip(), flags=re.IGNORECASE).strip()
    if short:
        e["category"] = short


def _shorten_venue_display(e: dict) -> None:
    v = e.get("venue")
    if not v or not isinstance(v, str):
        return
    n = v.strip()
    n2 = re.sub(r",\s*Zaragoza\.?\s*$", "", n, flags=re.IGNORECASE).strip()
    n2 = re.sub(r"\.\s*Zaragoza\s*$", "", n2, flags=re.IGNORECASE).strip()
    if n2 and n2 != n:
        e["venue"] = n2
        e["venue_slug"] = _slugify_venue_label(n2)


def _is_deportes_event(e: dict) -> bool:
    slug = (e.get("category_slug") or "").lower()
    cat = (e.get("category") or "").lower().strip()
    if slug == "deportes-en-zaragoza":
        return True
    return cat == "deportes en zaragoza" or cat.startswith("deportes en zaragoza")


def _is_taquilla_com_event(e: dict) -> bool:
    """
    Taquilla.com listings mix cities poorly (date-first, not Zaragoza-only).
    Drop any event whose detail link points at www.taquilla.com, except
    venue-specific scrapers like la_campana_underground.
    """
    if e.get("source") == "la_campana_underground":
        return False
    url = (e.get("detail_url") or "").strip().lower()
    return "taquilla.com" in url


def _filter_out_taquilla_com(events: List[dict]) -> List[dict]:
    return [e for e in events if not _is_taquilla_com_event(e)]


def _filter_out_deportes(events: List[dict]) -> List[dict]:
    return [e for e in events if not _is_deportes_event(e)]


def _is_infantil_event(e: dict) -> bool:
    slug = (e.get("category_slug") or "").strip().lower()
    cat = (e.get("category") or "").strip().lower()
    if slug == "infantil":
        return True
    return cat in ("infantil", "infancia") or cat.startswith("infantil")


def _filter_out_infantil(events: List[dict]) -> List[dict]:
    return [e for e in events if not _is_infantil_event(e)]


def _is_exposicion_event(e: dict) -> bool:
    """Exhibitions are out of scope (agenda is performing arts / live shows)."""
    t = (e.get("title") or "").strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        t = t.replace(a, b)
    if t.startswith("exposicion") or " exposicion " in f" {t} ":
        return True
    # Long multi-month runs with museum opening hours (e.g. "Goya. Del museo al Palacio").
    d0, d1 = _event_date_span(e)
    if not d0 or not d1:
        return False
    span_days = max(0, (d1 - d0).days)
    if span_days < 60:
        return False
    if "museo" in t:
        return True
    start = _event_start_hhmm(e)
    return bool(start and "08:00" <= start <= "12:00")


def _filter_out_exposiciones(events: List[dict]) -> List[dict]:
    return [e for e in events if not _is_exposicion_event(e)]


def _norm_title_for_dedupe(title: str) -> str:
    t = (title or "").lower()
    for a, b in (
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ü", "u"),
        ("ö", "o"),
        ("ä", "a"),
        ("ñ", "n"),
        ("’", "'"),
        ("‘", "'"),
        ("´", "'"),
    ):
        t = t.replace(a, b)
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    # Drop common leading articles so "THE FLAMIN GROOVIES" ≈ "FLAMIN GROOVIES"
    t = re.sub(r"^(the|los|las|el|la|un|una)\s+", "", t)
    return t


_SOURCE_PRIORITY = {
    # Prefer the venue's own agenda when the same show appears elsewhere.
    "rockandbluescafe": 0,
    "creedence": 0,
    "teatro_esquinas": 0,
    "sotano_magico": 0,
    "foodtrucks": 0,
    "jardin_de_las_artes": 0,
    "sala_oasis": 0,
    "la_campana_underground": 0,
    "corazon_verde": 0,
    "eventos_curados": 0,
    "lalata": 0,
    "lalata_entradas": 0,
    "ibercaja_teatro_principal": 3,
    # City-wide / transversal aggregators lose to venue scrapers.
    "fiestas_pilar": 7,
    "conciertos_club": 8,
    # Venue ticket sites are thinner than Aragón en Vivo (fuller title + price).
    "aragonenvivo": 9,
    "belushi": 10,
    "elcrapula": 10,
    "bomboyplatillo": 11,
}


def _source_priority(e: dict) -> int:
    return _SOURCE_PRIORITY.get((e.get("source") or "").strip(), 5)


def _sala_day_dedupe_key(e: dict) -> tuple:
    """Misma sala + mismo día de inicio + título parecido → duplicado.

    Clock time is ignored so a venue listing still drops conciertos.club
    when only one of the two rows has (or disagrees on) the hour.
    """
    vs = e.get("venue_slug") or ""
    d = e["date_from"]
    ds = d.isoformat() if hasattr(d, "isoformat") else str(d)
    return (vs, ds, _norm_title_for_dedupe(e.get("title", "")))


def _title_date_venue_dedupe_key(e: dict) -> Tuple[str, str, str, str]:
    """Same day + normalized title + venue + time → one listing."""
    d = e["date_from"]
    ds = d.isoformat() if hasattr(d, "isoformat") else str(d)
    vs = (e.get("venue_slug") or "").strip().lower()
    if not vs:
        vs = _slugify_venue_label(e.get("venue") or "")
    tt = (e.get("time_text") or "").strip()
    return (ds, _norm_title_for_dedupe(e.get("title", "")), vs, tt)


def _dedupe_prefer_source_by_title_date_venue(events: List[dict]) -> List[dict]:
    """
    Collapse same title + date + venue + time, preferring venue-owned sources
    over transversal aggregators like Aragón en Vivo.
    Untimed rows still collapse against other untimed rows; timed matinee and
    evening of the same show stay distinct.
    """
    best: dict[Tuple[str, str, str, str], dict] = {}
    order: List[Tuple[str, str, str, str]] = []
    for e in events:
        key = _title_date_venue_dedupe_key(e)
        # Events without a usable title still pass through once.
        if not key[1]:
            order.append(("__raw__", str(id(e)), "", ""))
            best[order[-1]] = e
            continue
        prev = best.get(key)
        if prev is None:
            best[key] = e
            order.append(key)
            continue
        if _prefer_event_in_dedupe_pair(0, 1, [prev, e]) == 1:
            best[key] = e
    return [best[k] for k in order if k in best]


def _title_date_dedupe_key(e: dict) -> Tuple[str, str]:
    """Same calendar day + same normalized title (fallback when venue missing)."""
    d = e["date_from"]
    ds = d.isoformat() if hasattr(d, "isoformat") else str(d)
    return (ds, _norm_title_for_dedupe(e.get("title", "")))


def _dedupe_first_by_title_and_date(events: List[dict]) -> List[dict]:
    """Keep first occurrence per title+date (merge order already prefers Rock & Blues)."""
    seen: set[Tuple[str, str]] = set()
    out: List[dict] = []
    for e in events:
        key = _title_date_dedupe_key(e)
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


_TITLE_BOILERPLATE_RE = re.compile(
    r"\b("
    r"(las?\s+)?food\s*trucks?(\s+zaragoza)?|"
    r"especial\s+pilares?|"
    r"fiestas?\s+del\s+pilar|"
    r"club\s+de\s+comedia"
    r")\b",
    re.IGNORECASE,
)

_TITLE_STOPWORDS = {
    "y",
    "de",
    "la",
    "el",
    "los",
    "las",
    "del",
    "en",
    "con",
    "un",
    "una",
    "por",
    "para",
    "al",
    "a",
    "o",
    "e",
    "the",
    "and",
    "vs",
    "no",
    "es",
    "esto",
}


def _title_simplified_for_similarity(title: str) -> str:
    """
    Produce a simplified title to compare near-duplicates.
    Removes bracketed qualifiers and normalizes separators to catch cases like:
      "BAND (USA)" vs "BAND"
      "BAND - Rock / USA" vs "BAND"
    """
    t = (title or "").strip()
    if not t:
        return ""
    # Drop bracketed qualifiers: "(...)" or "[...]"
    t = re.sub(r"\([^)]{0,80}\)", " ", t)
    t = re.sub(r"\[[^\]]{0,80}\]", " ", t)
    t = _TITLE_BOILERPLATE_RE.sub(" ", t)
    # Prefer the informative side of separators (e.g. "Las Food Trucks · ARTISTA").
    parts = re.split(r"\s*[/|·]\s*|\s+[-–—]\s+", t, maxsplit=1)
    if len(parts) == 2:
        left, right = parts[0].strip(), parts[1].strip()
        left_core = _TITLE_BOILERPLATE_RE.sub(" ", left).strip()
        right_core = _TITLE_BOILERPLATE_RE.sub(" ", right).strip()
        if left_core and right_core:
            t = left  # "BAND - Rock / USA" style: keep left
        else:
            t = right_core or left_core or left or right
    else:
        t = parts[0]
    # Normalize and remove punctuation
    return _norm_title_for_dedupe(t)


def _significant_title_tokens(title: str) -> set:
    """Tokens useful for fuzzy matching (boilerplate and stopwords removed)."""
    t = _title_simplified_for_similarity(title)
    # Also strip boilerplate that sits after a separator (e.g. "Act · Las Food Trucks")
    t = _TITLE_BOILERPLATE_RE.sub(" ", t)
    t = _norm_title_for_dedupe(t)
    out: set = set()
    for w in t.split():
        if w in _TITLE_STOPWORDS:
            continue
        # Keep digits ("2 kinders"); drop other 1-char noise.
        if len(w) < 2 and not w.isdigit():
            continue
        if w.endswith("s") and len(w) > 4 and not w.isdigit():
            w = w[:-1]
        out.add(w)
    return out


def _title_match_variants(title: str) -> List[str]:
    """
    Variants used for near-duplicate checks.
    Aragón en Vivo often uses "ARTIST – SHOW"; Belushi tickets often use only SHOW.
    Keep both dash sides so either form can match.
    """
    raw = (title or "").strip()
    if not raw:
        return []
    out: List[str] = []
    seen: set[str] = set()

    def _add(s: str) -> None:
        n = _norm_title_for_dedupe(s)
        if n and n not in seen:
            seen.add(n)
            out.append(n)

    _add(_title_simplified_for_similarity(raw))
    _add(raw)
    for part in re.split(r"\s+[-–—]\s+", raw):
        _add(part)
    return out


def _titles_near_duplicate(a: str, b: str) -> bool:
    """
    True when titles are almost the same, differing mainly in qualifiers.
    Heuristic: substring match, high token overlap, or shorter title's
    significant tokens contained in the longer (e.g. Belushi "2 KINDERS"
    vs Ayuntamiento "Mariano… 2 kinder güenos").
    """
    va = _title_match_variants(a)
    vb = _title_match_variants(b)
    if not va or not vb:
        return False
    for sa in va:
        for sb in vb:
            if sa == sb:
                return True
            if (sa in sb or sb in sa) and min(len(sa), len(sb)) >= 3:
                return True
            ta, tb = set(sa.split()), set(sb.split())
            if ta and tb:
                inter = len(ta & tb)
                union = len(ta | tb)
                jacc = inter / union if union else 0.0
                if jacc >= 0.85 and min(len(ta), len(tb)) >= 2:
                    return True

    sa_tok = _significant_title_tokens(a)
    sb_tok = _significant_title_tokens(b)
    # Also try significant tokens of the show side after a dash.
    for part in re.split(r"\s+[-–—]\s+", (a or "").strip())[1:]:
        sa_tok |= _significant_title_tokens(part)
    for part in re.split(r"\s+[-–—]\s+", (b or "").strip())[1:]:
        sb_tok |= _significant_title_tokens(part)
    if not sa_tok or not sb_tok:
        return False
    small, large = (sa_tok, sb_tok) if len(sa_tok) <= len(sb_tok) else (sb_tok, sa_tok)
    # Full containment of the shorter distinctive title (allows a single strong token).
    if small <= large and (len(small) >= 2 or (len(small) == 1 and len(next(iter(small))) >= 5)):
        return True
    # Partial overlap must be strong — avoid merging "Galder Varas" solo with "Lamine VS Varas".
    if len(small) < 2:
        return False
    return (len(small & large) / len(small)) >= 0.75

def _as_date(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if v:
        try:
            return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def _event_date_span(e: dict) -> Tuple[Optional[date], Optional[date]]:
    d0 = _as_date(e.get("date_from"))
    d1 = _as_date(e.get("date_to")) or d0
    return d0, d1


def _dates_overlap(a: dict, b: dict) -> bool:
    a0, a1 = _event_date_span(a)
    b0, b1 = _event_date_span(b)
    if not a0 or not b0 or not a1 or not b1:
        return False
    return a0 <= b1 and b0 <= a1


def _category_genericity(e: dict) -> int:
    """Higher = more generic. Espectáculos loses to Teatro/Musical/etc."""
    slug = (e.get("category_slug") or "").strip().lower()
    cat = (e.get("category") or "").strip().lower()
    if slug in ("espectaculos-en-zaragoza",) or cat in (
        "espectáculos",
        "espectaculos",
        "espectáculos en zaragoza",
        "espectaculos en zaragoza",
    ):
        return 100
    return 0


def _date_span_days(e: dict) -> int:
    d0, d1 = _event_date_span(e)
    if not d0 or not d1:
        return 10**6
    return max(0, (d1 - d0).days)


def _prefer_event_in_dedupe_pair(keep_i: int, other_j: int, events: List[dict]) -> int:
    """
    Return the index to keep between two near-duplicate events.
    Prefer specific categories over Espectáculos. Sala Oasis and La Lata
    beat conciertos.club even when only the aggregator has a clock time.
    At Belushi / El Refugio del Crápula, Aragón en Vivo beats the ticket-site feed.
    Otherwise prefer timed / shorter-span listings, then venue-owned sources,
    else the simpler title.
    """
    ei, ej = events[keep_i], events[other_j]
    si = (ei.get("source") or "").strip()
    sj = (ej.get("source") or "").strip()
    if si != sj and "conciertos_club" in (si, sj):
        pi, pj = _source_priority(ei), _source_priority(ej)
        if pi != pj:
            winner = keep_i if pi < pj else other_j
            if (events[winner].get("source") or "").strip() != "conciertos_club":
                return winner
    if si != sj and "aragonenvivo" in (si, sj):
        ticket = sj if si == "aragonenvivo" else si
        if ticket in _AE_OVER_TICKET_VENUES and (
            _is_ae_over_ticket_venue(ei, ticket) or _is_ae_over_ticket_venue(ej, ticket)
        ):
            return keep_i if si == "aragonenvivo" else other_j
    ci, cj = _category_genericity(ei), _category_genericity(ej)
    if ci != cj:
        return keep_i if ci < cj else other_j
    ti_has = 0 if (ei.get("time_text") or "").strip() else 1
    tj_has = 0 if (ej.get("time_text") or "").strip() else 1
    if ti_has != tj_has:
        return keep_i if ti_has < tj_has else other_j
    si_span, sj_span = _date_span_days(ei), _date_span_days(ej)
    if si_span != sj_span:
        return keep_i if si_span < sj_span else other_j
    pi, pj = _source_priority(ei), _source_priority(ej)
    if pi != pj:
        return keep_i if pi < pj else other_j
    ti, tj = ei.get("title") or "", ej.get("title") or ""
    si = _title_simplified_for_similarity(ti)
    sj = _title_simplified_for_similarity(tj)
    if (len(si), len(ti.strip())) <= (len(sj), len(tj.strip())):
        return keep_i
    return other_j
def _dedupe_near_titles_grouped(
    events: List[dict],
    group_key_fn: Callable[[dict], Optional[tuple]],
    *,
    respect_distinct_times: bool = False,
) -> List[dict]:
    """Collapse near-duplicate titles within each group key."""
    groups: DefaultDict[tuple, List[int]] = defaultdict(list)
    for i, e in enumerate(events):
        key = group_key_fn(e)
        if not key:
            continue
        groups[key].append(i)

    drop: set[int] = set()
    for idxs in groups.values():
        if len(idxs) < 2:
            continue
        kept: List[int] = []
        for i in idxs:
            if i in drop:
                continue
            ti = events[i].get("title") or ""
            time_i = (events[i].get("time_text") or "").strip()
            matched = False
            for j in kept:
                tj = events[j].get("title") or ""
                if not _titles_near_duplicate(ti, tj):
                    continue
                if respect_distinct_times:
                    time_j = (events[j].get("time_text") or "").strip()
                    # Matinee vs evening of the same show must both stay.
                    if time_i and time_j and time_i != time_j:
                        continue
                winner = _prefer_event_in_dedupe_pair(j, i, events)
                loser = i if winner == j else j
                drop.add(loser)
                if winner == i:
                    kept.remove(j)
                    kept.append(i)
                matched = True
                break
            if not matched and i not in drop:
                kept.append(i)

    if not drop:
        return events
    return [e for k, e in enumerate(events) if k not in drop]


def _dedupe_near_titles_same_venue_day_keep_simplest(events: List[dict]) -> List[dict]:
    """
    If two events share venue + day and their titles are near-duplicates,
    keep only one: prefer venue-owned sources, else simplest title.
    Distinct clock times (matinee/evening) are kept; a timed listing still
    collapses an untimed duplicate from another source.
    """

    def key_fn(e: dict) -> Optional[tuple]:
        vs = (e.get("venue_slug") or "").strip()
        d = e.get("date_from")
        ds = d.isoformat() if hasattr(d, "isoformat") else str(d or "")
        if not vs or not ds:
            return None
        return (vs, ds)

    return _dedupe_near_titles_grouped(
        events, key_fn, respect_distinct_times=True
    )

def _dedupe_near_titles_same_venue_day_time(events: List[dict]) -> List[dict]:
    """
    Same venue + calendar day + clock time with near-duplicate titles → one row.
    Catches cases like Belushi "2 KINDERS ESPECIAL PILARES" vs Ayuntamiento
    "Mariano Bartolomé… 2 kinder güenos" at 20:00.
    """

    def key_fn(e: dict) -> Optional[tuple]:
        vs = (e.get("venue_slug") or "").strip()
        d = e.get("date_from")
        ds = d.isoformat() if hasattr(d, "isoformat") else str(d or "")
        tt = (e.get("time_text") or "").strip()
        if not vs or not ds or not tt:
            return None
        return (vs, ds, tt)

    return _dedupe_near_titles_grouped(events, key_fn)


def _dedupe_near_titles_same_venue_overlapping_dates(events: List[dict]) -> List[dict]:
    """
    Same venue + near title + overlapping date ranges → one row.
    Drops generic multi-day "Espectáculos" listings (e.g. Houdini on Cultura)
    when a more specific Teatro/Musical session covers the same run.
    Does not collapse matinee vs evening of the same show.
    """
    by_venue: DefaultDict[str, List[int]] = defaultdict(list)
    for i, e in enumerate(events):
        vs = (e.get("venue_slug") or "").strip()
        if not vs:
            continue
        by_venue[vs].append(i)

    drop: set[int] = set()
    for idxs in by_venue.values():
        if len(idxs) < 2:
            continue
        for a_pos, i in enumerate(idxs):
            if i in drop:
                continue
            ti = events[i].get("title") or ""
            for j in idxs[a_pos + 1 :]:
                if j in drop:
                    continue
                tj = events[j].get("title") or ""
                if not _titles_near_duplicate(ti, tj):
                    continue
                if not _dates_overlap(events[i], events[j]):
                    continue

                span_i, span_j = _date_span_days(events[i]), _date_span_days(events[j])
                time_i = (events[i].get("time_text") or "").strip()
                time_j = (events[j].get("time_text") or "").strip()
                # Keep distinct clock times on the same day (matinee / evening).
                if (
                    span_i == 0
                    and span_j == 0
                    and time_i
                    and time_j
                    and time_i != time_j
                ):
                    continue
                # Only collapse generic-vs-specific or multi-day vs session.
                gen_i = _category_genericity(events[i])
                gen_j = _category_genericity(events[j])
                if gen_i == gen_j == 0 and span_i == 0 and span_j == 0:
                    continue

                winner = _prefer_event_in_dedupe_pair(i, j, events)
                loser = j if winner == i else i
                drop.add(loser)
                if loser == i:
                    break

    if not drop:
        return events
    return [e for k, e in enumerate(events) if k not in drop]
def _drop_conciertos_club_if_duplicate_sala(events: List[dict]) -> List[dict]:
    """
    Si el mismo concierto (sala + día + título normalizado) viene de otra fuente,
    elimina la copia de conciertos_club.
    """
    groups: DefaultDict[Tuple[str, str, str], List[int]] = defaultdict(list)
    for i, e in enumerate(events):
        groups[_sala_day_dedupe_key(e)].append(i)
    remove: set[int] = set()
    for idxs in groups.values():
        if len(idxs) < 2:
            continue
        group_events = [events[i] for i in idxs]
        has_other = any(ge.get("source") != "conciertos_club" for ge in group_events)
        if not has_other:
            continue
        for i in idxs:
            if events[i].get("source") == "conciertos_club":
                remove.add(i)
    return [e for i, e in enumerate(events) if i not in remove]


# Ticket-site scrapers that lose to Aragón en Vivo at the same venue/slot.
_AE_OVER_TICKET_VENUES = {
    "belushi": {
        "slugs": {"belushi", "belushi-club-de-comedia"},
        "needles": ("belushi",),
    },
    "elcrapula": {
        "slugs": {
            "el-refugio-del-crapula",
            "refugio-del-crapula",
            "elcrapula",
        },
        "needles": ("crapula",),
    },
}


def _is_ae_over_ticket_venue(e: dict, ticket_source: str) -> bool:
    cfg = _AE_OVER_TICKET_VENUES.get(ticket_source)
    if not cfg:
        return False
    vs = (e.get("venue_slug") or "").strip().lower()
    if vs in cfg["slugs"]:
        return True
    hay = f"{vs} {(e.get('venue') or '').lower()}"
    return any(n in hay for n in cfg["needles"])


def _is_belushi_venue(e: dict) -> bool:
    return _is_ae_over_ticket_venue(e, "belushi")


def _drop_ticket_if_aragonenvivo_same_slot(events: List[dict]) -> List[dict]:
    """
    At Belushi / El Refugio del Crápula, Aragón en Vivo has fuller titles and prices.
    Drop the ticket-site copy of the same day+time slot.
    """
    groups: DefaultDict[Tuple[str, str, str], List[int]] = defaultdict(list)
    for i, e in enumerate(events):
        for ticket_source in _AE_OVER_TICKET_VENUES:
            if not _is_ae_over_ticket_venue(e, ticket_source):
                continue
            d = e.get("date_from")
            ds = d.isoformat() if hasattr(d, "isoformat") else str(d or "")
            tt = (e.get("time_text") or "").strip()
            if not ds:
                continue
            groups[(ticket_source, ds, tt)].append(i)
            break

    remove: set[int] = set()
    for (ticket_source, _ds, _tt), idxs in groups.items():
        if len(idxs) < 2:
            continue
        has_ae = any(events[i].get("source") == "aragonenvivo" for i in idxs)
        if not has_ae:
            continue
        for i in idxs:
            if events[i].get("source") == ticket_source:
                remove.add(i)
    if not remove:
        return events
    return [e for i, e in enumerate(events) if i not in remove]


def _drop_belushi_if_aragonenvivo_same_slot(events: List[dict]) -> List[dict]:
    """Back-compat alias; prefer _drop_ticket_if_aragonenvivo_same_slot."""
    return _drop_ticket_if_aragonenvivo_same_slot(events)


def _extract_hhmm_times(time_text: Optional[str]) -> List[str]:
    """Parse HH:MM tokens from a time_text (supports '17:00 / 20:30')."""
    if not time_text:
        return []
    out: List[str] = []
    for m in re.finditer(r"\b(\d{1,2}):(\d{2})\b", time_text):
        out.append(f"{int(m.group(1)):02d}:{m.group(2)}")
    return out


def _combine_time_texts(*texts: Optional[str]) -> Optional[str]:
    """Merge showtimes into a single 'HH:MM / HH:MM' string (sorted, unique)."""
    times: List[str] = []
    seen: set[str] = set()
    for raw in texts:
        for t in _extract_hhmm_times(raw):
            if t in seen:
                continue
            seen.add(t)
            times.append(t)
    if not times:
        return None
    times.sort()
    return " / ".join(times)


def _merge_same_day_showtimes(events: List[dict]) -> List[dict]:
    """
    Same venue + same calendar day + near-duplicate title at different hours
    → one event with combined time_text (e.g. Houdini "17:00 / 20:30").
    """
    by_venue_day: DefaultDict[Tuple[str, str], List[int]] = defaultdict(list)
    for i, e in enumerate(events):
        vs = (e.get("venue_slug") or "").strip()
        d = e.get("date_from")
        ds = d.isoformat() if hasattr(d, "isoformat") else str(d or "")
        if not vs or not ds:
            continue
        by_venue_day[(vs, ds)].append(i)

    drop: set[int] = set()
    merged_into: dict[int, dict] = {}

    for idxs in by_venue_day.values():
        if len(idxs) < 2:
            continue
        clusters: List[List[int]] = []
        for i in idxs:
            if i in drop:
                continue
            ti = events[i].get("title") or ""
            placed = False
            for cluster in clusters:
                tj = events[cluster[0]].get("title") or ""
                if _titles_near_duplicate(ti, tj):
                    cluster.append(i)
                    placed = True
                    break
            if not placed:
                clusters.append([i])

        for cluster in clusters:
            if len(cluster) < 2:
                continue
            # Pick the preferred row as base, then fold all times into it.
            winner = cluster[0]
            for other in cluster[1:]:
                winner = _prefer_event_in_dedupe_pair(winner, other, events)
            base = dict(events[winner])
            times = _combine_time_texts(
                *(events[k].get("time_text") for k in cluster)
            )
            if times:
                base["time_text"] = times
            merged_into[winner] = base
            for k in cluster:
                if k != winner:
                    drop.add(k)

    if not drop and not merged_into:
        return events
    out: List[dict] = []
    for i, e in enumerate(events):
        if i in drop:
            continue
        out.append(merged_into.get(i, e))
    return out


def _coerce_event_dates(event: dict) -> None:
    """Ensure date_from/date_to are datetime.date (disk/API caches may use strings)."""
    for key in ("date_from", "date_to"):
        v = event.get(key)
        if isinstance(v, datetime):
            event[key] = v.date()
        elif isinstance(v, date):
            continue
        elif v:
            try:
                event[key] = datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
            except ValueError:
                pass


_ROCK_BLUES_HOME = "https://www.rockandbluescafe.com/"
_ROCK_BLUES_VENUE_SLUGS = {
    "rock-y-blues-cafe",
    "rock-y-blues",
    "rock-and-blues-cafe",
    "rock-blues-cafe",
}


def _force_rock_blues_detail_url(event: dict) -> None:
    """Rock & Blues free-entry / SweetCaroline links break; always use the café site."""
    src = (event.get("source") or "").strip()
    vs = (event.get("venue_slug") or "").strip().lower()
    if src == "rockandbluescafe" or vs in _ROCK_BLUES_VENUE_SLUGS or "rock" in vs and "blues" in vs:
        event["detail_url"] = _ROCK_BLUES_HOME


def _merge_source_results(chunks: List[List[dict]]) -> List[dict]:
    events: List[dict] = []
    for part in chunks:
        events.extend(part)
    for e in events:
        _coerce_event_dates(e)
        _canonicalize_venue(e)
        _canonicalize_category(e)
        _force_rock_blues_detail_url(e)
        if e.get("source") in (
            "rockandbluescafe",
            "lalata",
            "lalata_entradas",
            "sala_oasis",
            "la_campana_underground",
            "corazon_verde",
            "conciertos_club",
        ):
            e["category"] = "Conciertos en Zaragoza"
            e["category_slug"] = "conciertos-en-zaragoza"
    events = _drop_conciertos_club_if_duplicate_sala(events)
    events = _drop_ticket_if_aragonenvivo_same_slot(events)
    events = _filter_out_deportes(events)
    events = _filter_out_infantil(events)
    events = _filter_out_exposiciones(events)
    events = _filter_out_taquilla_com(events)
    for e in events:
        _shorten_category_display(e)
        _shorten_venue_display(e)
        _canonicalize_venue(e)
        _force_rock_blues_detail_url(e)
    # Same title+date+venue → one row; venue-owned sources win over aggregators.
    # Prefer specific categories (Teatro/Musical) over generic Espectáculos.
    events = _dedupe_prefer_source_by_title_date_venue(events)
    events = _dedupe_near_titles_same_venue_day_time(events)
    events = _dedupe_near_titles_same_venue_day_keep_simplest(events)
    events = _dedupe_near_titles_same_venue_overlapping_dates(events)
    # Same show on the same day at 17:00 and 20:30 → one row "17:00 / 20:30".
    events = _merge_same_day_showtimes(events)
    for e in events:
        _canonicalize_venue(e)
        _force_rock_blues_detail_url(e)
    return events


def _safe_fetch(fn: Callable[[], List[dict]]) -> List[dict]:
    try:
        out = fn()
        return out if isinstance(out, list) else []
    except Exception:
        return []


def _load_all_sources_parallel(
    timeout_seconds: Optional[float] = None,
    max_workers: Optional[int] = None,
) -> List[dict]:
    fetchers: List[Callable[[], List[dict]]] = [
        # Taquilla.com y Zaragozala omitidos.
        get_rock_events,
        get_lata_events,
        get_sala_oasis_events,
        get_la_campana_underground_events,
        get_corazon_verde_events,
        get_eventos_curados_events,
        get_elcrapula_events,
        get_zaragoza_events,
        get_creedence_events,
        get_ibercaja_teatro_principal_events,
        get_belushi_events,
        get_teatro_esquinas_events,
        get_centros_civicos_events,
        get_conciertos_club_events,
        # Extra sources at the end so dedupe keeps earlier sources.
        get_aragonenvivo_events,
        get_bomboyplatillo_events,
        get_foodtrucks_events,
        get_jardin_de_las_artes_events,
        get_fiestas_pilar_events,
        get_sotano_magico_events,
    ]
    workers_cap = _AGGREGATOR_MAX_WORKERS if max_workers is None else int(max_workers)
    workers = min(max(1, workers_cap), len(fetchers))
    limit = (
        _AGGREGATOR_FETCH_TIMEOUT_SECONDS
        if timeout_seconds is None
        else float(timeout_seconds)
    )
    # Respect short timeouts (disk-cache warm). Do not floor at 5s.
    wait_timeout = max(0.05, limit)
    chunks: List[List[dict]] = [[] for _ in fetchers]
    ex = ThreadPoolExecutor(max_workers=workers)
    try:
        future_map = {ex.submit(_safe_fetch, fn): idx for idx, fn in enumerate(fetchers)}
        done, _pending = wait(future_map.keys(), timeout=wait_timeout)
        for fut in done:
            idx = future_map[fut]
            try:
                chunks[idx] = fut.result()
            except Exception:
                chunks[idx] = []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return _merge_source_results(chunks)


def _events_cache_score(events: List[dict]) -> Tuple[int, int, int]:
    """Prefer caches with more upcoming events and more sources over raw size."""
    today = date.today()
    horizon = today + timedelta(days=90)
    upcoming = 0
    sources: set[str] = set()
    for e in events:
        src = e.get("source")
        if src:
            sources.add(str(src))
        df, dt = e.get("date_from"), e.get("date_to")
        if not isinstance(df, date):
            continue
        if not isinstance(dt, date):
            dt = df
        if dt >= today and df <= horizon:
            upcoming += 1
    return (upcoming, len(sources), len(events))


def _events_cache_fresh() -> bool:
    if not _EVENTS_CACHE or _EVENTS_CACHE_AT is None:
        return False
    return (time.time() - _EVENTS_CACHE_AT) < _EVENTS_CACHE_TTL_SECONDS


def _maybe_set_events_cache(events: List[dict]) -> None:
    """Install events into memory cache when they score at least as well as current."""
    global _EVENTS_CACHE, _EVENTS_CACHE_AT
    if not events:
        return
    score = _events_cache_score(events)
    with _EVENTS_CACHE_LOCK:
        if not _EVENTS_CACHE or score >= _events_cache_score(_EVENTS_CACHE):
            _EVENTS_CACHE = events
            _EVENTS_CACHE_AT = time.time()


def _fetch_all_events_blocking() -> List[dict]:
    """Load every source (parallel by default) and coerce dates. May take seconds."""
    if os.environ.get("AGGREGATOR_SEQUENTIAL", "0") == "1":
        events = _merge_source_results(
            [
                get_rock_events(),
                get_lata_events(),
                get_sala_oasis_events(),
                get_la_campana_underground_events(),
                get_corazon_verde_events(),
                get_eventos_curados_events(),
                get_elcrapula_events(),
                get_zaragoza_events(),
                get_creedence_events(),
                get_ibercaja_teatro_principal_events(),
                get_belushi_events(),
                get_teatro_esquinas_events(),
                get_centros_civicos_events(),
                get_conciertos_club_events(),
                # Extra sources at the end so dedupe keeps earlier sources.
                get_aragonenvivo_events(),
                get_bomboyplatillo_events(),
                get_foodtrucks_events(),
                get_jardin_de_las_artes_events(),
                get_fiestas_pilar_events(),
                get_sotano_magico_events(),
            ]
        )
    else:
        events = _load_all_sources_parallel()
    for e in events:
        _coerce_event_dates(e)
    # Never pin an empty / no-upcoming list when disk still has agenda items.
    if _events_cache_score(events)[0] == 0:
        disk_events = _load_all_sources_parallel()
        for e in disk_events:
            _coerce_event_dates(e)
        if _events_cache_score(disk_events) > _events_cache_score(events):
            events = disk_events
    return events


def _refresh_events_cache_background() -> None:
    """Stale-while-revalidate: refresh sources without blocking the request."""
    global _EVENTS_CACHE, _EVENTS_CACHE_AT, _EVENTS_CACHE_REFRESHING
    try:
        events = _fetch_all_events_blocking()
        with _EVENTS_CACHE_LOCK:
            # Prefer a non-empty refresh; keep previous if the pass timed out empty.
            if events:
                _EVENTS_CACHE = events
                _EVENTS_CACHE_AT = time.time()
            elif _EVENTS_CACHE:
                # Touch TTL so we do not spin-refresh on every request after a failure.
                _EVENTS_CACHE_AT = time.time()
    except Exception:
        pass
    finally:
        with _EVENTS_CACHE_LOCK:
            _EVENTS_CACHE_REFRESHING = False


def _schedule_events_cache_refresh() -> None:
    global _EVENTS_CACHE_REFRESHING
    with _EVENTS_CACHE_LOCK:
        if _EVENTS_CACHE_REFRESHING:
            return
        _EVENTS_CACHE_REFRESHING = True
    threading.Thread(
        target=_refresh_events_cache_background,
        daemon=True,
        name="refresh-events-cache",
    ).start()


def get_events_cached():
    """
    In-memory events cache.

    Fresh hits return immediately. Expired hits return the last known list and
    refresh in the background (stale-while-revalidate) so page loads stay fast.
    Only a true cold start (empty cache) blocks on a full scrape.
    """
    global _EVENTS_CACHE, _EVENTS_CACHE_AT

    # Treat [] as uncached so a timed-out cold start can retry.
    if _events_cache_fresh():
        return _EVENTS_CACHE

    with _EVENTS_CACHE_LOCK:
        if _events_cache_fresh():
            return _EVENTS_CACHE
        # Have something to show → serve it and refresh later.
        if _EVENTS_CACHE:
            stale = _EVENTS_CACHE
            already = _EVENTS_CACHE_REFRESHING
        else:
            stale = None
            already = False

    if stale is not None:
        if not already:
            _schedule_events_cache_refresh()
        return stale

    # Cold start: must block once.
    with _EVENTS_CACHE_LOCK:
        if _events_cache_fresh():
            return _EVENTS_CACHE
        if _EVENTS_CACHE:
            _schedule_events_cache_refresh()
            return _EVENTS_CACHE
        events = _fetch_all_events_blocking()
        # Never pin an empty list forever (cold-start timeouts).
        _EVENTS_CACHE = events or None
        _EVENTS_CACHE_AT = time.time() if _EVENTS_CACHE else None
        return events or []


def _available_categories(events):
    cats = {}
    for e in events:
        slug = e.get("category_slug")
        if slug and slug not in ("aragon-en-vivo", "zaragoza-cultura", "bombo-y-platillo", "elcrapula", "zaragozala"):
            cats[slug] = e["category"]

    # Orden explícito de conceptos artísticos
    ordered_slugs_priority = [
        "conciertos-en-zaragoza",
        "teatro",
        "comedia",
        "espectaculos-en-zaragoza",
        "musical",
        "opera",
        "danza",
        "cine",
        "exposiciones",
    ]

    def _sort_key(slug):
        if slug in ordered_slugs_priority:
            return (0, ordered_slugs_priority.index(slug))
        return (1, cats.get(slug, "").lower())

    sorted_slugs = sorted(cats.keys(), key=_sort_key)
    return [{"slug": k, "name": cats[k]} for k in sorted_slugs]


def _add_months(d: date, months: int) -> date:
    """Return d shifted by `months` calendar months (day clamped to month length)."""
    m0 = d.month - 1 + months
    y = d.year + m0 // 12
    m = m0 % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


# Dedicated venue scrapers — always listed even if disk cache is stale/past-only.
_CORE_VENUES: Dict[str, str] = {
    "auditorio-de-zaragoza": "Auditorio de Zaragoza",
    "belushi-club-de-comedia": "Belushi Club de Comedia",
    "el-jardin-de-las-artes": "El Jardín de las Artes",
    "el-refugio-del-crapula": "El Refugio del Crápula",
    "el-sotano-magico": "El Sótano Mágico",
    "el-corazon-verde": "El Corazón Verde",
    "la-lata-de-bombillas": "La Lata de Bombillas",
    "sala-oasis-club-zaragoza": "Sala Oasis Club",
    "parque-san-pablo": "Parque San Pablo",
    "rock-y-blues-cafe": "Rock & Blues Café",
    "sala-creedence-zaragoza": "Sala Creedence",
    "teatro-de-las-esquinas": "Teatro de las Esquinas",
    "teatro-principal-zaragoza": "Teatro Principal",
}


def _available_venues_for_select(
    events: List[dict],
    *,
    horizon_months: int = 6,
) -> List[dict]:
    """
    Flat venue list for the filter dropdown.

    Includes:
    - core rooms we scrape directly (always, so a stale cache does not hide them)
    - any other room with at least one event in the next `horizon_months` months
    Auditorio de Zaragoza is one entry covering all its rooms.
    """
    today = date.today()
    horizon_to = _add_months(today, horizon_months)
    venues: dict[str, str] = dict(_CORE_VENUES)
    has_auditorio = True  # always offer the Auditorio aggregate entry
    for e in events:
        vs = e.get("venue_slug")
        if not vs:
            continue
        _coerce_event_dates(e)
        df = e.get("date_from")
        dt = e.get("date_to") or df
        if not isinstance(df, date):
            continue
        if not isinstance(dt, date):
            dt = df
        # Prefer live display names from events for core venues.
        if vs in venues and e.get("venue"):
            if vs != AUDITORIO_ZARAGOZA_FILTER_SLUG and not _slug_is_auditorio_zaragoza(vs):
                venues[vs] = e.get("venue") or venues[vs]
        # Overlaps [today, horizon_to] → keep non-core rooms with upcoming shows.
        if dt < today or df > horizon_to:
            continue
        if _slug_is_auditorio_zaragoza(vs):
            has_auditorio = True
            continue
        if vs not in venues:
            venues[vs] = e.get("venue") or vs

    # Auditorio is listed once via the aggregate slug, not per-room.
    venues.pop("auditorio-de-zaragoza", None)
    for slug in list(venues):
        if _slug_is_auditorio_zaragoza(slug):
            venues.pop(slug, None)
            has_auditorio = True

    rows: List[dict] = []
    if has_auditorio:
        rows.append(
            {
                "slug": AUDITORIO_ZARAGOZA_FILTER_SLUG,
                "name": _CORE_VENUES.get(
                    AUDITORIO_ZARAGOZA_FILTER_SLUG, "Auditorio de Zaragoza"
                ),
            }
        )
    for slug, name in venues.items():
        rows.append({"slug": slug, "name": name})
    rows.sort(key=lambda x: (x["name"] or "").lower())
    return rows


def _parse_filters(args):
    today = date.today()
    default_from = today
    # Default range: today through +6 days (one week inclusive), same as /m.
    default_to = today + timedelta(days=6)

    def parse_yyyy_mm_dd(v, default):
        if not v:
            return default
        return datetime.strptime(v, "%Y-%m-%d").date()

    date_from = parse_yyyy_mm_dd(args.get("date_from"), default_from)
    date_to = parse_yyyy_mm_dd(args.get("date_to"), default_to)

    category_slugs = _normalize_category_filter_slugs(_parse_multi_slugs(args, "category"))
    # Desktop UI still uses a single select; expose first slug (or "all").
    category_slug = (
        "all"
        if category_slugs == ["all"]
        else category_slugs[0]
    )
    venue_slugs = _parse_multi_slugs(args, "venue")
    q = (args.get("q") or "").strip()
    include_centros_civicos = (args.get("centros") or "").strip() in {"1", "true", "on", "yes"}

    # Never look at the past: agenda is forward-looking from today.
    if date_from < today:
        date_from = today
    if date_to < today:
        date_to = today

    # Asegurar rango coherente
    if date_to < date_from:
        date_from, date_to = date_to, date_from

    return {
        "date_from": date_from,
        "date_to": date_to,
        "category_slug": category_slug,
        "category_slugs": category_slugs,
        "q": q,
        "venue_slugs": venue_slugs,
        "include_centros_civicos": include_centros_civicos,
    }


def _events_map_points(events: List[dict]) -> List[dict]:
    """Marcadores para Leaflet (solo eventos con coordenadas)."""
    out: List[dict] = []
    for e in events:
        lat, lon = e.get("venue_lat"), e.get("venue_lon")
        if lat is None or lon is None:
            continue
        df, dt = e["date_from"], e["date_to"]
        if df == dt:
            date_text = _fmt_mmm_dd_yyyy(df)
        else:
            date_text = f"{_fmt_mmm_dd_yyyy(df)} a {_fmt_mmm_dd_yyyy(dt)}"
        out.append(
            {
                "lat": float(lat),
                "lon": float(lon),
                "title": e.get("title") or "",
                "venue": (e.get("venue") or "").strip(),
                "date_text": date_text,
                "detail_url": (e.get("detail_url") or "").strip(),
            }
        )
    return out


def _events_export_payload(events: List[dict]) -> List[dict]:
    """Datos serializables para exportar a HTML desde el navegador."""
    return [
        {
            "date_from": e["date_from"].isoformat(),
            "date_to": e["date_to"].isoformat(),
            "title": e["title"],
            "venue": (e.get("venue") or "").strip(),
            "detail_url": (e.get("detail_url") or "").strip(),
            "time_text": (e.get("time_text") or "").strip() or None,
            "venue_lat": e.get("venue_lat"),
            "venue_lon": e.get("venue_lon"),
            "price_text": e.get("price_text"),
            "price_min_eur": e.get("price_min_eur"),
        }
        for e in events
    ]


def _parse_iso_date_str(s: str) -> date:
    if not s or not isinstance(s, str):
        raise ValueError("invalid date string")
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def _fmt_long_es(d: date) -> str:
    return f"{_WEEKDAYS_ES[d.weekday()]}, {d.day} de {_MONTHS_ES[d.month - 1]} de {d.year}"


def _fmt_date_span_title_es(d1: date, d2: date) -> str:
    """Date filter range for PDF title: Spanish, compact (no weekday)."""
    m1 = _MONTHS_ES[d1.month - 1]
    m2 = _MONTHS_ES[d2.month - 1]
    if d1 == d2:
        return f"{d1.day} de {m1} de {d1.year}"
    if d1.year == d2.year:
        if d1.month == d2.month:
            return f"Del {d1.day} al {d2.day} de {m1} de {d1.year}"
        return f"Del {d1.day} de {m1} al {d2.day} de {m2} de {d1.year}"
    return f"Del {d1.day} de {m1} de {d1.year} al {d2.day} de {m2} de {d2.year}"


def _event_price_display(ev: dict) -> str:
    """Texto de precio para export (prioriza price_text del scraper)."""
    pt = ev.get("price_text")
    if pt is not None and str(pt).strip():
        return str(pt).strip()
    pm = ev.get("price_min_eur")
    if pm is not None:
        try:
            v = float(pm)
            if abs(v - round(v)) < 0.001:
                return f"{int(round(v))} EUR"
            return f"{round(v, 2)} EUR"
        except (TypeError, ValueError):
            pass
    return ""


def _sort_events_for_export(events: List[dict]) -> List[dict]:
    return sorted(events, key=_sort_key_date_time_venue)


def _event_details_line(ev: dict) -> str:
    """Time · venue · price for export rows (day is shown in section header)."""
    parts: List[str] = []
    venue = (ev.get("venue") or "").strip()
    time_text = (ev.get("time_text") or "").strip()
    price_disp = _event_price_display(ev)
    if time_text:
        parts.append(time_text)
    if venue:
        parts.append(venue)
    if price_disp:
        parts.append(price_disp)
    return " · ".join(parts)


def _group_export_events_by_day(
    events: List[dict],
    range_from: Optional[date] = None,
    range_to: Optional[date] = None,
) -> List[dict]:
    """Group export payload by day; multi-day events appear on each overlapping day."""
    floor = range_from
    ceiling = range_to
    expanded: List[dict] = []
    for ev in events:
        try:
            df = _parse_iso_date_str(str(ev.get("date_from") or ""))
            dt = _parse_iso_date_str(str(ev.get("date_to") or ev.get("date_from") or ""))
        except ValueError:
            continue
        start = df
        end = dt
        if floor is not None:
            start = max(start, floor)
        if ceiling is not None:
            end = min(end, ceiling)
        if end < start:
            continue
        day = start
        while day <= end:
            row = dict(ev)
            row["_day"] = day
            expanded.append(row)
            day += timedelta(days=1)
    expanded.sort(key=lambda e: _sort_key_date_time_venue(e, day_field="_day"))
    groups: List[dict] = []
    for day, chunk in groupby(expanded, key=lambda e: e["_day"]):
        day_events = []
        for ev in chunk:
            day_events.append(
                {
                    "title": (ev.get("title") or "").strip() or "(sin título)",
                    "detail_url": (ev.get("detail_url") or "").strip(),
                    "details_line": _event_details_line(ev),
                }
            )
        groups.append({"day": day, "events": day_events})
    return groups


def _build_agenda_html(meta: dict, events: List[dict]) -> str:
    """Self-contained HTML export for the selected events."""
    df = _parse_iso_date_str(meta["date_from"])
    dt = _parse_iso_date_str(meta["date_to"])
    events_by_day = _group_export_events_by_day(events, range_from=df, range_to=dt)
    return render_template(
        "agenda_export.html",
        meta=meta,
        events_by_day=events_by_day,
        events_count=len(events),
        date_span=_fmt_date_span_title_es(df, dt),
        generated_at=datetime.now(),
    )


def _build_export_meta(parsed: dict, categories: List[dict], venues: List[dict]) -> dict:
    """Resumen de filtros para export (PDF / metadatos)."""
    cat_slugs = parsed.get("category_slugs") or [parsed.get("category_slug", "all")]
    if not cat_slugs or cat_slugs == ["all"]:
        cat_name = "Todas"
    else:
        names: List[str] = []
        for slug in cat_slugs:
            found = next((c["name"] for c in categories if c["slug"] == slug), None)
            names.append(found or slug)
        cat_name = ", ".join(names) if names else "Todas"

    vslugs = parsed.get("venue_slugs") or ["all"]
    if not vslugs or vslugs == ["all"]:
        venue_label = "Todas"
    else:
        names: List[str] = []
        # If Auditorio is selected, represent it as a single entry.
        if any(s == AUDITORIO_ZARAGOZA_FILTER_SLUG for s in vslugs):
            names.append("Auditorio de Zaragoza")
        for s in vslugs:
            if s in ("all", AUDITORIO_ZARAGOZA_FILTER_SLUG):
                continue
            found = next((v["name"] for v in venues if v["slug"] == s), None)
            names.append(found or s)
        venue_label = ", ".join([n for n in names if n]) if names else "Todas"

    return {
        "date_from": parsed["date_from"].isoformat(),
        "date_to": parsed["date_to"].isoformat(),
        "category": cat_name,
        "venues": venue_label,
        "q": (parsed.get("q") or "").strip(),
        "centros": bool(parsed.get("include_centros_civicos")),
    }


def _event_start_hhmm(e: dict) -> str:
    """Earliest HH:MM in time_text, or '' when the event has no clock time."""
    times = _extract_hhmm_times((e.get("time_text") or "").strip() or None)
    if not times:
        return ""
    return min(times)


def _sort_day_key(value: Any) -> str:
    """Normalize date / date-like values for stable chronological sorting."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value or "").strip()
    return raw[:10] if len(raw) >= 10 else raw


def _sort_key_date_time_venue(e: dict, day_field: str = "date_from") -> tuple:
    """
    Day, then start time, then venue (case-insensitive), then title.
    Events without a clock time sort after timed events that day.
    Events with no venue name sort after those with a venue at the same time.
    """
    day_key = _sort_day_key(e.get(day_field))
    start = _event_start_hhmm(e)
    # Empty start → after any real HH:MM ("99:99" sorts after "23:59").
    time_key = start or "99:99"
    v = (e.get("venue") or "").strip().lower()
    t = (e.get("title") or "").lower()
    if v:
        return (day_key, time_key, 0, v, t)
    return (day_key, time_key, 1, "", t)


def _group_events_by_day(
    events: List[dict],
    range_from: Optional[date] = None,
    range_to: Optional[date] = None,
) -> List[Tuple[date, List[dict]]]:
    """Split events into day groups. Multi-day events appear on every day they
    overlap the visible range (never before range_from / today)."""
    if not events:
        return []
    floor = range_from or date.today()
    ceiling = range_to
    cleaned: List[dict] = []
    for idx, e in enumerate(events):
        _coerce_event_dates(e)
        df = e.get("date_from")
        dt = e.get("date_to")
        if not isinstance(df, date):
            continue
        if not isinstance(dt, date):
            dt = df
        if dt < floor:
            continue
        start = df if df >= floor else floor
        end = dt
        if ceiling is not None:
            end = min(end, ceiling)
        if end < start:
            continue
        day = start
        while day <= end:
            e2 = dict(e)
            e2["_day"] = day
            e2["_export_idx"] = idx
            cleaned.append(e2)
            day += timedelta(days=1)
    if not cleaned:
        return []
    cleaned.sort(key=lambda e: _sort_key_date_time_venue(e, day_field="_day"))
    return [(d, list(g)) for d, g in groupby(cleaned, key=lambda e: e["_day"])]


def _filter_events(events, args_like):
    # `args_like` puede ser:
    # - un diccionario ya parseado por `_parse_filters` (con `date_from`/`date_to` como `date`)
    # - `request.args` (MultiDict) u otro mapping con `get()`
    if (
        isinstance(args_like, dict)
        and isinstance(args_like.get("date_from"), date)
        and isinstance(args_like.get("date_to"), date)
    ):
        parsed = args_like
    else:
        parsed = _parse_filters(args_like)
    date_from = parsed["date_from"]
    date_to = parsed["date_to"]
    category_slugs = parsed.get("category_slugs") or [parsed.get("category_slug", "all")]
    q = parsed.get("q", "").lower()
    venue_slugs = parsed.get("venue_slugs") or ["all"]
    include_centros_civicos = bool(parsed.get("include_centros_civicos"))

    def overlaps(e):
        df = e["date_from"] if isinstance(e["date_from"], date) else datetime.strptime(str(e["date_from"])[:10], "%Y-%m-%d").date()
        dt = e["date_to"] if isinstance(e["date_to"], date) else datetime.strptime(str(e["date_to"])[:10], "%Y-%m-%d").date()
        return dt >= date_from and df <= date_to

    filtered = [e for e in events if overlaps(e)]
    if category_slugs and category_slugs != ["all"]:
        wanted_cats = set(category_slugs)
        filtered = [e for e in filtered if e.get("category_slug") in wanted_cats]
    if q:
        filtered = [e for e in filtered if q in e["title"].lower()]
    if venue_slugs and venue_slugs != ["all"]:
        wanted = set([s for s in venue_slugs if s and s != "all"])
        if AUDITORIO_ZARAGOZA_FILTER_SLUG in wanted:
            filtered = [
                e
                for e in filtered
                if _slug_is_auditorio_zaragoza(e.get("venue_slug"))
                or (e.get("venue_slug") in wanted)
            ]
        else:
            filtered = [e for e in filtered if e.get("venue_slug") in wanted]

    return sorted(filtered, key=_sort_key_date_time_venue)


def _with_venue_coords(events):
    """
    Enriquece cada evento con `venue_lat`/`venue_lon` usando caché geocoding.
    """
    # Cache local durante esta request para no repetir por evento
    coords_cache = {}
    for e in events:
        vs = e.get("venue_slug")
        if not vs:
            e["venue_lat"] = None
            e["venue_lon"] = None
            continue
        if vs in coords_cache:
            latlon = coords_cache[vs]
        else:
            latlon = get_venue_coords(e.get("venue") or vs, vs)
            coords_cache[vs] = latlon

        if latlon:
            e["venue_lat"] = latlon[0]
            e["venue_lon"] = latlon[1]
        else:
            e["venue_lat"] = None
            e["venue_lon"] = None
    return events


if __name__ == "__main__":
    # Configuración mínima
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("DEBUG", "0") == "1"

    app = create_app()
    app.run(host=host, port=port, debug=debug)

