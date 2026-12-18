"""
La Campana Underground (Zaragoza) — programación en taquilla.com.
https://www.taquilla.com/zaragoza/la-campana-underground-zaragoza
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

BASE_URL = "https://www.taquilla.com"
LIST_URL = f"{BASE_URL}/zaragoza/la-campana-underground-zaragoza"

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
CACHE_FILE = CACHE_DIR / "la_campana_underground_events.json"
DEFAULT_TTL_SECONDS = 6 * 60 * 60  # 6h
_CACHE_SCHEMA_VERSION = 1

SOURCE = "la_campana_underground"
VENUE_NAME = "La Campana Underground"
VENUE_SLUG = "la-campana-underground-zaragoza"
CATEGORY = "Conciertos en Zaragoza"
CATEGORY_SLUG = "conciertos-en-zaragoza"

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

_RANGE_RE = re.compile(r"Del\s+(\d{2}-\d{2}-\d{4})\s+al\s+(\d{2}-\d{2}-\d{4})")
_SINGLE_RE = re.compile(r"\bEl\s+(\d{2}-\d{2}-\d{4})\b")
_PRICE_RE = re.compile(r"Desde\s*([0-9.,]+)\s*€")


def _headers() -> Dict[str, str]:
    return {
        "User-Agent": _UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": BASE_URL + "/zaragoza",
    }


def _parse_date_ddmmyyyy(s: str) -> Optional[date]:
    try:
        return datetime.strptime((s or "").strip(), "%d-%m-%Y").date()
    except ValueError:
        return None


def _parse_price(text: str) -> tuple[Optional[str], Optional[float]]:
    m = _PRICE_RE.search(text)
    if not m:
        return None, None
    raw = m.group(1)
    price_text = f"Desde {raw}€"
    try:
        price_min_eur = float(raw.replace(".", "").replace(",", "."))
    except ValueError:
        price_min_eur = None
    return price_text, price_min_eur


def _parse_dates(text: str) -> tuple[Optional[date], Optional[date]]:
    m = _RANGE_RE.search(text)
    if m:
        d1 = _parse_date_ddmmyyyy(m.group(1))
        d2 = _parse_date_ddmmyyyy(m.group(2))
        if d1 and d2:
            return d1, d2
    m = _SINGLE_RE.search(text)
    if m:
        d = _parse_date_ddmmyyyy(m.group(1))
        if d:
            return d, d
    return None, None


def parse_events_html(html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    today = date.today()
    out: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()

    for el in soup.select('a[href*="t10cityorder=Zaragoza"], [data-link*="t10cityorder=Zaragoza"]'):
        href = (el.get("href") or el.get("data-link") or "").strip()
        if not href:
            continue
        detail_url = urljoin(BASE_URL, href)
        if detail_url in seen_urls:
            continue

        container = el.parent.parent if el.parent and el.parent.parent else el.parent
        if not container:
            continue
        card_text = " ".join(container.get_text(" ", strip=True).split())
        date_from, date_to = _parse_dates(card_text)
        if not date_from or not date_to or date_to < today:
            continue

        # Title is inside the link/element; sometimes prefixed by category like "Conciertos Los Boltancheros"
        title = " ".join(el.get_text(" ", strip=True).split())
        for prefix in ("Conciertos ", "Teatro ", "Espectáculos ", "Monólogos ", "Festivales "):
            if title.startswith(prefix):
                title = title[len(prefix):].strip()
                break
        if not title:
            continue

        price_text, price_min_eur = _parse_price(card_text)
        seen_urls.add(detail_url)
        out.append(
            {
                "title": title,
                "category": CATEGORY,
                "category_slug": CATEGORY_SLUG,
                "venue": VENUE_NAME,
                "venue_slug": VENUE_SLUG,
                "date_from": date_from,
                "date_to": date_to,
                "time_text": None,
                "price_text": price_text,
                "price_min_eur": price_min_eur,
                "detail_url": detail_url,
                "source": SOURCE,
            }
        )

    out.sort(key=lambda e: (e["date_from"], e["title"].lower()))
    return out


def scrape_events_list() -> List[Dict[str, Any]]:
    r = requests.get(LIST_URL, headers=_headers(), timeout=12)
    r.raise_for_status()
    return parse_events_html(r.text)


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

