"""Global routes: redirect home, health, static assets, login."""

from __future__ import annotations

from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    jsonify,
    redirect,
    request,
    send_from_directory,
    url_for,
)

bp = Blueprint("root", __name__)


def _redirect_legacy(endpoint: str, **values):
    """Permanent redirect that keeps the original query string."""
    target = url_for(endpoint, **values)
    qs = request.query_string.decode("utf-8", errors="replace")
    if qs:
        target = f"{target}?{qs}"
    return redirect(target, code=301)


@bp.get("/")
def redirect_home():
    return _redirect_legacy("city.index", slug="zaragoza")


@bp.get("/m")
def redirect_legacy_mobile():
    """Keep old bookmarks, PWAs, APKs and printed QR codes working."""
    return _redirect_legacy("city.mobile", slug="zaragoza")


@bp.get("/api/events")
def redirect_legacy_api_events():
    return _redirect_legacy("city.api_events", slug="zaragoza")


@bp.get("/api/meta")
def redirect_legacy_api_meta():
    return _redirect_legacy("city.api_meta", slug="zaragoza")


@bp.get("/json")
@bp.get("/json/")
def redirect_legacy_json_index():
    return _redirect_legacy("city.cache_json_index", slug="zaragoza")


@bp.get("/json/<name>")
def redirect_legacy_json_file(name: str):
    return _redirect_legacy("city.cache_json_file", slug="zaragoza", name=name)


@bp.get("/healthz")
def healthz():
    return jsonify({"ok": True})


@bp.get("/favicon.png")
def favicon_png():
    root = Path(current_app.root_path).parent
    return send_from_directory(root, "favicon.png", mimetype="image/png")


@bp.get("/favicon.ico")
def favicon_ico():
    root = Path(current_app.root_path).parent
    return send_from_directory(root, "favicon.png", mimetype="image/png")


@bp.get("/qr-eventosZaC.png")
def qr_eventos_png():
    root = Path(current_app.root_path).parent
    return send_from_directory(root, "qr-eventosZaC.png", mimetype="image/png")


@bp.get("/manifest.webmanifest")
def web_manifest():
    root = Path(current_app.root_path).parent
    return send_from_directory(
        root / "static",
        "manifest.webmanifest",
        mimetype="application/manifest+json",
    )


@bp.get("/sw.js")
def service_worker():
    root = Path(current_app.root_path).parent
    resp = send_from_directory(
        root / "static",
        "sw.js",
        mimetype="application/javascript",
    )
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.get("/.well-known/assetlinks.json")
def asset_links():
    root = Path(current_app.root_path).parent
    return send_from_directory(
        root / "static" / ".well-known",
        "assetlinks.json",
        mimetype="application/json",
    )
