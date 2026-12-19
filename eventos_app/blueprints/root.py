"""Global routes: redirect home, health, static assets, login."""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, current_app, jsonify, redirect, send_from_directory, url_for

bp = Blueprint("root", __name__)


@bp.get("/")
def redirect_home():
    return redirect(url_for("city.index", slug="zaragoza"), code=302)


@bp.get("/m")
def redirect_legacy_mobile():
    """Keep old PWA/APK start URL working after the /zaragoza/ prefix."""
    return redirect(url_for("city.mobile", slug="zaragoza"), code=302)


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
