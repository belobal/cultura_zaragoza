"""Outbound email helpers (stdlib SMTP)."""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Iterable, List, Optional

from eventos_app import db as dbmod

log = logging.getLogger(__name__)


def resolve_notify_email(agenda: Optional[dict] = None) -> str:
    """Prefer agenda.notify_email, then settings, then NOTIFY_EMAIL env."""
    import os

    if agenda:
        raw = (agenda.get("notify_email") or "").strip()
        if raw:
            return raw
    setting = (dbmod.get_setting("notify_email") or "").strip()
    if setting:
        return setting
    return (os.environ.get("NOTIFY_EMAIL") or "").strip()


def _truthy(raw: str, default: bool = False) -> bool:
    s = (raw or "").strip().lower()
    if not s:
        return default
    return s not in ("0", "false", "no", "off")


def send_email(
    to_addrs: Iterable[str],
    subject: str,
    body: str,
    *,
    reply_to: Optional[str] = None,
) -> bool:
    """Send email; returns True/False. Prefer send_email_result for error detail."""
    ok, _err = send_email_result(
        to_addrs, subject, body, reply_to=reply_to
    )
    return ok


def send_email_result(
    to_addrs: Iterable[str],
    subject: str,
    body: str,
    *,
    reply_to: Optional[str] = None,
) -> tuple[bool, str]:
    """
    Send a plain-text email via SMTP.

    Uses settings from the DB (admin-editable), with env fallback via get_smtp_settings().
    Returns (ok, error_message). error_message is empty on success.
    """
    recipients = [a.strip() for a in to_addrs if (a or "").strip()]
    if not recipients:
        log.warning("send_email: no recipients")
        return False, "No hay destinatarios."

    cfg = dbmod.get_smtp_settings()
    host = (cfg.get("smtp_host") or "").strip()
    if not host:
        log.warning("send_email: SMTP host not set; skipping mail to %s", recipients)
        return False, "Host SMTP no configurado."

    try:
        port = int((cfg.get("smtp_port") or "587").strip() or "587")
    except ValueError:
        port = 587
    user = (cfg.get("smtp_user") or "").strip()
    password = cfg.get("smtp_password") or ""
    from_addr = (cfg.get("smtp_from") or user or recipients[0]).strip()
    use_tls = _truthy(cfg.get("smtp_tls") or "1", default=True)
    use_ssl = _truthy(cfg.get("smtp_ssl") or "0", default=False)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = ", ".join(recipients)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)

    try:
        if use_ssl:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                if use_tls:
                    context = ssl.create_default_context()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        return True, ""
    except Exception as exc:
        log.exception("send_email failed to %s", recipients)
        return False, str(exc) or "Error SMTP desconocido."


def public_base_url() -> str:
    """Absolute site origin for links in emails."""
    import os

    from flask import has_request_context, request

    configured = (
        os.environ.get("PUBLIC_BASE_URL")
        or os.environ.get("BASE_URL")
        or ""
    ).strip().rstrip("/")
    if configured:
        return configured
    if has_request_context():
        return (request.url_root or "").rstrip("/")
    return "https://eventos.elebe.at"


def review_proposals_url() -> str:
    """Absolute URL to the admin proposals moderation page."""
    from flask import has_app_context, has_request_context, url_for

    if has_app_context() and has_request_context():
        try:
            return url_for("admin_panel.proposals", _external=True)
        except Exception:
            pass
    return public_base_url() + "/admin/propuestas/"


def notify_contribution(
    agenda: dict,
    *,
    events: List[dict],
    sender_name: str = "",
    sender_note: str = "",
    kind: str = "new",
) -> bool:
    """
    Email agenda admins about new or reopened contributions.

    kind: 'new' | 'updated' (after previous approve/reject).
    """
    to_addr = resolve_notify_email(agenda)
    if not to_addr:
        log.warning("notify_contribution: no notify email configured")
        return False

    slug = agenda.get("slug") or "?"
    name = agenda.get("name") or slug
    label = "Nueva propuesta" if kind == "new" else "Propuesta actualizada (revisión)"
    review_url = review_proposals_url()
    lines = [
        f"{label} para la agenda «{name}».",
        "",
        "Revisar propuestas:",
        review_url,
        "",
        f"Agenda: {slug}",
        f"Quién: {sender_name or '—'}",
    ]
    if sender_note:
        lines.append(f"Nota: {sender_note}")
    lines.append("")
    for i, ev in enumerate(events, 1):
        lines.append(f"{i}. {ev.get('title') or '—'}")
        lines.append(
            "   "
            + " · ".join(
                x
                for x in [
                    ev.get("date_from") or "",
                    ev.get("time_text") or "",
                    ev.get("venue") or "",
                    ev.get("category") or "",
                ]
                if x
            )
        )
        if ev.get("client_id"):
            lines.append(f"   id: {ev['client_id']}")
        lines.append("")
    lines.append("—")
    lines.append(f"Abrir panel: {review_url}")

    subject = f"[Eventos] {label}: {name}"
    return send_email([to_addr], subject, "\n".join(lines))
