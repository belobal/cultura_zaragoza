"""
Sala Oasis (Zaragoza) — agenda propia.
https://www.salaoasis.com/agenda-oasis/

EventON loads the list via AJAX (`/?evo-ajax=eventon_init_load`).
The shortcode on the page is pinned to the current month; we ask for the
next months so the same concerts are not left only on conciertos.club.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

AGENDA_URL = "https://www.salaoasis.com/agenda-oasis/"
AJAX_URL = "https://www.salaoasis.com/?evo-ajax=eventon_init_load"

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
CACHE_FILE = CACHE_DIR / "sala_oasis_events.json"
DEFAULT_TTL_SECONDS = 6 * 60 * 60  # 6h
_CACHE_SCHEMA_VERSION = 1

SOURCE = "sala_oasis"
VENUE_NAME = "Sala Oasis Club"
VENUE_SLUG = "sala-oasis-club-zaragoza"
CATEGORY = "Conciertos en Zaragoza"
CATEGORY_SLUG = "conciertos-en-zaragoza"

# Months requested from EventON (UI horizon is 6).
_HORIZON_MONTHS = 8

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

_START_RE = re.compile(
    r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s](\d{1,2}):(\d{2}))?"
)


def _headers() -> Dict[str, str]:
    return {
        "User-Agent": _UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/json,*/*;q=0.8",
        "Referer": AGENDA_URL,
    }


def _fetch(url: str, *, data: Optional[list] = None, timeout: int = 12) -> requests.Response:
    if data is None:
        r = requests.get(url, headers=_headers(), timeout=timeout)
    else:
        r = requests.post(
            url,
            data=data,
            headers={**_headers(), "X-Requested-With": "XMLHttpRequest"},
            timeout=timeout,
        )
    r.raise_for_status()
    return r


def _add_months(d: date, months: int) -> date:
    m0 = d.month - 1 + months
    y = d.year + m0 // 12
    m = m0 % 12 + 1
    return date(y, m, 1)


def _unix_utc(d: date) -> str:
    dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return str(int(dt.timestamp()))


def _parse_start(raw: str) -> tuple[Optional[date], Optional[str]]:
    """
    EventON emits '2026-12-11T21:00+0:00' and '2027-1-9T22:00+0:00'.
    The clock matches the agenda and conciertos.club; do not shift the offset.
    """
    m = _START_RE.match((raw or "").strip())
    if not m:
        return None, None
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, None
    time_text = None
    if m.group(4) is not None:
        time_text = f"{int(m.group(4)):02d}:{m.group(5)}"
    return d, time_text


def _shortcode_from_agenda(html: str) -> tuple[str, Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    cal = soup.select_one(".ajde_evcal_calendar")
    sc_el = cal.select_one("[data-sc]") if cal else None
    if not cal or not sc_el or not sc_el.get("data-sc"):
        raise ValueError("eventon calendar shortcode missing")
    sc = json.loads(sc_el["data-sc"])
    if not isinstance(sc, dict):
        raise ValueError("eventon shortcode is not an object")
    today = date.today()
    start = date(today.year, today.month, 1)
    end = _add_months(start, _HORIZON_MONTHS)
    sc["number_of_months"] = str(_HORIZON_MONTHS)
    sc["fixed_month"] = "0"
    sc["fixed_year"] = "0"
    sc["event_past_future"] = "future"
    sc["focus_start_date_range"] = _unix_utc(start)
    sc["focus_end_date_range"] = _unix_utc(end)
    cal_id = (cal.get("id") or "evcal_calendar_858").strip()
    return cal_id, sc


def _events_html(cal_id: str, sc: Dict[str, Any]) -> str:
    flat = [
        (f"cals[{cal_id}][sc][{k}]", "" if v is None else str(v))
        for k, v in sc.items()
    ]
    payload = _fetch(AJAX_URL, data=flat).json()
    cals = payload.get("cals") or {}
    block = cals.get(cal_id) or {}
    html = block.get("html") or ""
    if not isinstance(html, str):
        return ""
    return html


def _parse_events(html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in soup.select(".eventon_list_event"):
        title_el = item.select_one(".evcal_event_title")
        title = (title_el.get_text(" ", strip=True) if title_el else "").strip()
        if not title:
            continue
        start_el = item.select_one('meta[itemprop="startDate"]')
        start_raw = (start_el.get("content") if start_el else "") or ""
        date_from, time_text = _parse_start(start_raw)
        if date_from is None:
            continue
        url_el = item.select_one('a[itemprop="url"][href]')
        detail = (url_el.get("href") if url_el else "") or ""
        detail = detail.strip() or AGENDA_URL
        key = f"{date_from.isoformat()}|{time_text or ''}|{title.lower()}"
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "title": title,
                "category": CATEGORY,
                "category_slug": CATEGORY_SLUG,
                "venue": VENUE_NAME,
                "venue_slug": VENUE_SLUG,
                "date_from": date_from,
                "date_to": date_from,
                "time_text": time_text,
                "price_text": None,
                "price_min_eur": None,
                "detail_url": detail,
                "source": SOURCE,
            }
        )
    today = date.today()
    out = [e for e in out if e["date_to"] >= today]
    out.sort(key=lambda e: (e["date_from"], e.get("time_text") or "", e["title"].lower()))
    return out


def scrape_events_list() -> List[Dict[str, Any]]:
    page = _fetch(AGENDA_URL, timeout=8).text
    cal_id, sc = _shortcode_from_agenda(page)
    return _parse_events(_events_html(cal_id, sc))


def _load_cache(ttl_seconds: int) -> Optional[List[Dict[str, Any]]]:
    if not CACHE_FILE.exists():
        return None
    try:
        payload = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if payload.get("schema_version") != _CACHE_SCHEMA_VERSION:
            return None
        fetched_at = payload.get("fetched_at")
        if fetched_at and ttl_seconds > 0:
            try:
                age = (datetime.utcnow() - datetime.fromisoformat(str(fetched_at))).total_seconds()
                if age > ttl_seconds:
                    return None
            except Exception:
                return None
        cleaned: List[Dict[str, Any]] = []
        for e in payload.get("events") or []:
            e2 = dict(e)
            if isinstance(e2.get("date_from"), str):
                e2["date_from"] = datetime.strptime(e2["date_from"], "%Y-%m-%d").date()
            if isinstance(e2.get("date_to"), str):
                e2["date_to"] = datetime.strptime(e2["date_to"], "%Y-%m-%d").date()
            e2.setdefault("source", SOURCE)
            e2.setdefault("venue", VENUE_NAME)
            e2.setdefault("venue_slug", VENUE_SLUG)
            cleaned.append(e2)
        return cleaned
    except Exception:
        return None


def _save_cache(events: List[Dict[str, Any]]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "fetched_at": datetime.utcnow().isoformat(),
        "events": [
            {
                **{k: v for k, v in e.items() if k not in {"date_from", "date_to"}},
                "date_from": e["date_from"].isoformat(),
                "date_to": e["date_to"].isoformat(),
            }
            for e in events
        ],
    }
    CACHE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def get_events() -> List[Dict[str, Any]]:
    ttl = int(os.environ.get("EVENT_CACHE_TTL_SECONDS", str(DEFAULT_TTL_SECONDS)))
    from scraper.cache_policy import STALE_TTL_SECONDS, get_disk_events

    cached = get_disk_events(_load_cache, ttl)
    if cached is not None:
        return cached
    try:
        events = scrape_events_list()
    except Exception:
        events = []
    if events:
        _save_cache(events)
        return events
    return _load_cache(STALE_TTL_SECONDS) or []
