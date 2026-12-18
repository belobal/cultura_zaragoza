"""Login / logout."""

from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from eventos_app.auth import attempt_login, login_required, login_user, logout_user
from eventos_app.csrf import validate_csrf

bp = Blueprint("auth", __name__, url_prefix="")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("user"):
        return redirect(request.args.get("next") or url_for("admin_panel.index"))
    error = None
    if request.method == "POST":
        validate_csrf()
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        user = attempt_login(email, password)
        if user:
            login_user(user)
            nxt = request.form.get("next") or request.args.get("next") or ""
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            if user.get("is_superadmin"):
                return redirect(url_for("admin_panel.index"))
            return redirect(url_for("root.redirect_home"))
        error = "Email o contraseña incorrectos."
        flash(error, "error")
    return render_template(
        "auth/login.html",
        next=request.args.get("next") or "",
        error=error,
    )


@bp.post("/logout")
@login_required
def logout():
    validate_csrf()
    logout_user()
    flash("Sesión cerrada.", "ok")
    return redirect(url_for("root.redirect_home"))
