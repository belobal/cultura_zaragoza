"""
El Corazón Verde (Zaragoza) — agenda propia.
https://elcorazonverdebar.com/agenda/

The /agenda/ page lists newsletter-style posts; each post body embeds
concert lines like:
  VIERNES 11 | 21:00 | MARIO MAS presenta FANDA'N'BLUES.
"""

from __future__ import annotations

import calendar
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

AGENDA_URL = "https://elcorazonverdebar.com/agenda/"
HOME_URL = "https://elcorazonverdebar.com/"

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
CACHE_FILE = CACHE_DIR / "corazon_verde_events.json"
DEFAULT_TTL_SECONDS = 6 * 60 * 60  # 6h
_CACHE_SCHEMA_VERSION = 1

SOURCE = "corazon_verde"
VENUE_NAME = "El Corazón Verde"
VENUE_SLUG = "el-corazon-verde"
CATEGORY = "Conciertos en Zaragoza"
CATEGORY_SLUG = "conciertos-en-zaragoza"

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

_WEEKDAYS = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "miércoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "sábado": 5,
    "domingo": 6,
}

_POST_URL_RE = re.compile(
    r"https?://elcorazonverdebar\.com/(20\d{2})/(\d{2})/(\d{2})/[^?#\s\"']+"
)
_EVENT_LINE_RE = re.compile(
    r"(?im)\b(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo)"
    r"\s+(\d{1,2})\s*\|\s*(\d{1,2}):(\d{2})\s*\|\s*([^\n|<]+)"
)


def _headers() -> Dict[str, str]:
    return {
        "User-Agent": _UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": HOME_URL,
    }


def _norm_title(title: str) -> str:
    t = (title or "").strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u")):
        t = t.replace(a, b)
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _clean_title(raw: str) -> str:
    t = (raw or "").strip()
    t = re.sub(r"\s+", " ", t)
    t = t.strip(" .·|-")
    # Drop lead-ins like "Doble concierto de lujo con ARTISTA".
    t = re.sub(
        r"(?i)^(doble\s+concierto(?:\s+de\s+lujo)?\s+con|emisi[oó]n\s+en\s+directo)\s+",
        "",
        t,
    ).strip(" .·|-")
    return t


def _add_months(d: date, months: int) -> date:
    m0 = d.month - 1 + months
    y = d.year + m0 // 12
    m = m0 % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def _resolve_event_date(
    post_date: date, weekday_name: str, day_num: int
) -> Optional[date]:
    """
    Map "VIERNES 11" to a calendar date near the post.
    Prefer the first month (post month … +2) where day_num exists and
    matches the weekday; otherwise take the first valid future day_num.
    """
    wd = _WEEKDAYS.get((weekday_name or "").strip().lower())
    if wd is None or not (1 <= day_num <= 31):
        return None
    floor = post_date - timedelta(days=1)
    candidates: List[date] = []
    for offset in range(0, 3):
        base = _add_months(date(post_date.year, post_date.month, 1), offset)
        last = calendar.monthrange(base.year, base.month)[1]
        if day_num > last:
            continue
        d = date(base.year, base.month, day_num)
        if d < floor:
            continue
        candidates.append(d)
        if d.weekday() == wd:
            return d
    return candidates[0] if candidates else None


def _post_date_from_url(url: str) -> Optional[date]:
    m = _POST_URL_RE.search(url or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _collect_post_urls(agenda_html: str) -> List[str]:
    soup = BeautifulSoup(agenda_html, "html.parser")
    out: List[str] = []
    seen: set[str] = set()
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        abs_url = urljoin(AGENDA_URL, href).split("#")[0].rstrip("/") + "/"
        # Normalize trailing slash
        if not abs_url.endswith("/"):
            abs_url += "/"
        m = _POST_URL_RE.search(abs_url)
        if not m:
            continue
        # Canonical without forcing slash mismatch
        canon = m.group(0)
        if not canon.endswith("/"):
            # keep as matched
            pass
        if canon in seen:
            continue
        seen.add(canon)
        out.append(canon)
    return out


def _parse_events_from_post(
    post_html: str, post_url: str, post_date: date
) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(post_html, "html.parser")
    content = soup.select_one(".entry-content, .post-content, article .entry-content")
    text = (content or soup).get_text("\n", strip=True)
    out: List[Dict[str, Any]] = []
    for m in _EVENT_LINE_RE.finditer(text):
        weekday, day_s, hh, mm, title_raw = m.groups()
        d = _resolve_event_date(post_date, weekday, int(day_s))
        if not d:
            continue
        title = _clean_title(title_raw)
        if not title or len(title) < 3:
            continue
        time_text = f"{int(hh):02d}:{mm}"
        out.append(
            {
                "title": title,
                "category": CATEGORY,
                "category_slug": CATEGORY_SLUG,
                "venue": VENUE_NAME,
                "venue_slug": VENUE_SLUG,
                "date_from": d,
                "date_to": d,
                "time_text": time_text,
                "price_text": None,
                "price_min_eur": None,
                "detail_url": post_url,
                "source": SOURCE,
            }
        )
    return out


def scrape_events() -> List[Dict[str, Any]]:
    r = requests.get(AGENDA_URL, headers=_headers(), timeout=12)
    r.raise_for_status()
    post_urls = _collect_post_urls(r.text)
    today = date.today()
    best: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for url in post_urls[:12]:
        post_date = _post_date_from_url(url)
        if not post_date:
            continue
        try:
            pr = requests.get(url, headers=_headers(), timeout=10)
            pr.raise_for_status()
        except Exception:
            continue
        for ev in _parse_events_from_post(pr.text, url, post_date):
            if ev["date_to"] < today:
                continue
            key = (
                ev["date_from"].isoformat(),
                ev.get("time_text") or "",
                _norm_title(ev["title"]),
            )
            prev = best.get(key)
            if prev is None or len(ev["title"]) < len(prev["title"]):
                best[key] = ev
    out = list(best.values())
    out.sort(key=lambda e: (e["date_from"], e.get("time_text") or "", e["title"].lower()))
    return out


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
                    datetime.utcnow() - datetime.fromisoformat(str(fetched_at))
                ).total_seconds()
                if age > ttl_seconds:
                    return None
            except Exception:
                return None
        cleaned: List[Dict[str, Any]] = []
        today = date.today()
        for e in payload.get("events") or []:
            e2 = dict(e)
            if isinstance(e2.get("date_from"), str):
                e2["date_from"] = datetime.strptime(e2["date_from"], "%Y-%m-%d").date()
            if isinstance(e2.get("date_to"), str):
                e2["date_to"] = datetime.strptime(e2["date_to"], "%Y-%m-%d").date()
            e2.setdefault("source", SOURCE)
            e2.setdefault("venue", VENUE_NAME)
            e2.setdefault("venue_slug", VENUE_SLUG)
            if e2.get("date_to") and e2["date_to"] >= today:
                cleaned.append(e2)
        if not cleaned:
            return None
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
    CACHE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def get_events() -> List[Dict[str, Any]]:
    ttl = int(os.environ.get("EVENT_CACHE_TTL_SECONDS", str(DEFAULT_TTL_SECONDS)))
    from scraper.cache_policy import STALE_TTL_SECONDS, get_disk_events

    cached = get_disk_events(_load_cache, ttl)
    if cached is not None:
        return cached
    try:
        events = scrape_events()
    except Exception:
        events = []
    if events:
        _save_cache(events)
        return events
    stale = _load_cache(STALE_TTL_SECONDS)
    return stale or []
