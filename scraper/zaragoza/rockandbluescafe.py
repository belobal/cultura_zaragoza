"""
Rock & Blues Café agenda.
https://www.rockandbluescafe.com/conciertos/

Public "Más info" links always go to the café homepage: SweetCaroline / ticket
URLs break for free-entry shows (e.g. Acceso Libre).
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

SOURCE_NAME = "Rock & Blues Café"
CAFE_HOME_URL = "https://www.rockandbluescafe.com/"
CAFE_CONCIERTOS_URL = "https://www.rockandbluescafe.com/conciertos/"
DETAIL_URL = CAFE_HOME_URL

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
CACHE_FILE = CACHE_DIR / "rockandbluescafe_events.json"

DEFAULT_TTL_SECONDS = 6 * 60 * 60  # 6h
_CACHE_SCHEMA_VERSION = 7

_MONTHS_ES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def _slugify_category(name: str) -> str:
    name = name.lower().strip()
    replacements = {
        "á": "a",
        "é": "e",
        "í": "i",
        "ó": "o",
        "ú": "u",
        "ñ": "n",
        " ": "-",
        "&": "y",
        "’": "",
    }
    for k, v in replacements.items():
        name = name.replace(k, v)
    name = re.sub(r"[^a-z0-9\-]", "", name)
    name = re.sub(r"\-+", "-", name).strip("-")
    return name


def _parse_iso_date(value) -> Optional[date]:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str) and value.strip():
        try:
            return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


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
                age = (
                    datetime.utcnow() - datetime.fromisoformat(fetched_at)
                ).total_seconds()
                if age > ttl_seconds:
                    return None
            except Exception:
                pass
        events = payload.get("events", [])
        cleaned: List[Dict[str, Any]] = []
        for e in events:
            e2 = dict(e)
            d_from = _parse_iso_date(e2.get("date_from"))
            d_to = _parse_iso_date(e2.get("date_to"))
            if not d_from or not d_to:
                continue
            e2["date_from"] = d_from
            e2["date_to"] = d_to
            e2.setdefault("venue", "Rock & Blues Café")
            e2.setdefault("venue_slug", "rock-y-blues-cafe")
            e2["detail_url"] = DETAIL_URL
            cleaned.append(e2)
        return cleaned
    except Exception:
        return None


def _save_cache(events: List[Dict[str, Any]]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "fetched_at": datetime.utcnow().isoformat(),
        "schema_version": _CACHE_SCHEMA_VERSION,
        "events": [
            {
                **{k: v for k, v in e.items() if k not in {"date_from", "date_to"}},
                "date_from": e["date_from"].isoformat(),
                "date_to": e["date_to"].isoformat(),
                "detail_url": DETAIL_URL,
            }
            for e in events
        ],
    }
    CACHE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _headers() -> Dict[str, str]:
    return {
        "User-Agent": _UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }


def _parse_date_from_href(href: str) -> Optional[date]:
    m = re.search(r"(\d{2})-(\d{2})-(\d{4})", href or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _parse_time_from_text(text: str) -> Optional[str]:
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", text or "")
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _parse_title(card_text: str, href: str) -> str:
    """Best-effort title from card text or URL slug."""
    t = re.sub(r"\s+", " ", (card_text or "")).strip()
    t = re.sub(r"(?i)^(acceso\s+libre|con\s+entrada)\s*", "", t).strip()
    # Drop trailing "3 DICIEMBRE · 21:00" style tail.
    t = re.sub(
        r"\s+\d{1,2}\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
        r"septiembre|setiembre|octubre|noviembre|diciembre)\b.*$",
        "",
        t,
        flags=re.I,
    ).strip()
    t = re.sub(r"\s*[·•]\s*\d{1,2}:\d{2}\s*$", "", t).strip()
    if t and len(t) >= 2:
        return t
    # Fallback: slug segment before -zaragoza-DD-MM-YYYY
    m = re.search(
        r"/conciertos/([^/]+?)(?:-zaragoza)?-\d{2}-\d{2}-\d{4}/?$", href or "", re.I
    )
    if m:
        return m.group(1).replace("-", " ").strip().title()
    return "Concierto"


def _extract_events_from_conciertos(html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    events: Dict[str, Dict[str, Any]] = {}
    cards = soup.select("article.rb-event-card")
    if not cards:
        # Fallback: any concert permalink with a date in the path.
        cards = []
        seen_href: set[str] = set()
        for a in soup.select('a[href*="/conciertos/"]'):
            href = (a.get("href") or "").strip()
            if not _parse_date_from_href(href):
                continue
            if href in seen_href:
                continue
            seen_href.add(href)
            cards.append(a)

    for card in cards:
        a = card if getattr(card, "name", "") == "a" else card.find("a", href=True)
        if not a:
            continue
        href = (a.get("href") or "").strip()
        if not href:
            continue
        href = urljoin(CAFE_CONCIERTOS_URL, href)
        d = _parse_date_from_href(href)
        if not d:
            continue

        blob = card.get_text(" ", strip=True)
        title = _parse_title(blob, href)
        time_text = _parse_time_from_text(blob)

        price_min_eur: Optional[float] = None
        price_text: Optional[str] = None
        low = blob.lower()
        if "acceso libre" in low:
            price_min_eur = 0.0
            price_text = "Acceso Libre"
        elif "con entrada" in low:
            price_text = "Con Entrada"

        venue_name = "Rock & Blues Café"
        venue_slug = _slugify_category(venue_name)
        category_name = f"{SOURCE_NAME} (Conciertos)"
        category_slug = _slugify_category(category_name)

        key = f"{title.lower()}|{d.isoformat()}|{time_text or ''}"
        events[key] = {
            "title": title,
            "category": category_name,
            "category_slug": category_slug,
            "venue": venue_name,
            "venue_slug": venue_slug,
            "date_from": d,
            "date_to": d,
            "time_text": time_text,
            "price_text": price_text,
            "price_min_eur": price_min_eur,
            "detail_url": DETAIL_URL,
            "source": "rockandbluescafe",
        }

    out = list(events.values())
    out.sort(key=lambda x: (x["date_from"], x.get("time_text") or "", x["title"]))
    return out


def scrape_events() -> List[Dict[str, Any]]:
    r = requests.get(CAFE_CONCIERTOS_URL, headers=_headers(), timeout=8)
    r.raise_for_status()
    return _extract_events_from_conciertos(r.text)


def get_events() -> List[Dict[str, Any]]:
    """
    Agenda de Rock & Blues Café from rockandbluescafe.com/conciertos/.
    """
    ttl_seconds = int(
        os.environ.get("EVENT_CACHE_TTL_SECONDS", str(DEFAULT_TTL_SECONDS))
    )
    from scraper.cache_policy import STALE_TTL_SECONDS, get_disk_events

    cached = get_disk_events(_load_cache, ttl_seconds)
    if cached is not None:
        return cached

    stale = _load_cache(ttl_seconds=STALE_TTL_SECONDS)
    try:
        events = scrape_events()
    except Exception:
        return stale or []
    if events:
        _save_cache(events)
        return events
    return stale or []
