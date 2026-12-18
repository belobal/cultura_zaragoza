"""
Centros Cívicos (Ayuntamiento de Zaragoza) — música y teatro.
https://www.zaragoza.es/sede/portal/centroscivicos/servicio/cultura/evento/list?idPortal=7

Only keeps events whose facets include Música / Concierto or Teatro y Artes Escénicas.
Courses/workshops are dropped.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from bs4 import BeautifulSoup

BASE = "https://www.zaragoza.es"
LIST_BASE_URL = f"{BASE}/sede/portal/centroscivicos/servicio/cultura/evento/list"
LIST_QUERY = {"idPortal": "7"}

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
CACHE_FILE = CACHE_DIR / "centros_civicos_events.json"
DEFAULT_TTL_SECONDS = 6 * 60 * 60  # 6h
_CACHE_SCHEMA_VERSION = 3
_DEFAULT_HORIZON_DAYS = 90

_HTTP_TIMEOUT = float(os.environ.get("FETCH_TIMEOUT", "8"))
_DETAIL_TIMEOUT = float(os.environ.get("CENTROS_CIVICOS_DETAIL_TIMEOUT", "12"))
_DETAIL_WORKERS = int(os.environ.get("CENTROS_CIVICOS_DETAIL_WORKERS", "8"))
# 0 = no limit (scrape the full listing).
_MAX_LIST_PAGES = int(os.environ.get("CENTROS_CIVICOS_MAX_PAGES", "0"))
_MAX_DETAIL_IDS = int(os.environ.get("CENTROS_CIVICOS_MAX_IDS", "0"))

SOURCE = "centros_civicos"

_MUSIC_THEMES = {
    "musica",
    "concierto",
    "conciertos",
}
_THEATER_THEMES = {
    "teatro y artes escenicas",
    "teatro",
}

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

_COURSES_WORKSHOPS_RE = re.compile(r"\b(curso|cursos|taller|talleres)\b", re.IGNORECASE)


def _headers() -> Dict[str, str]:
    return {
        "User-Agent": _UA,
        "Accept-Language": "es-ES,es;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }


def _fetch(url: str, params: Optional[Dict[str, str]] = None, timeout: Optional[float] = None) -> str:
    r = requests.get(
        url,
        params=params,
        headers=_headers(),
        timeout=timeout or _HTTP_TIMEOUT,
    )
    r.raise_for_status()
    return r.text


def _norm_text(s: str) -> str:
    s = (s or "").strip().lower()
    # Facets sometimes appear as literal "M\\u00fasica" in markup.
    if "\\u" in s:
        try:
            s = s.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
    repl = {
        "á": "a",
        "é": "e",
        "í": "i",
        "ó": "o",
        "ú": "u",
        "ñ": "n",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    s = re.sub(r"\s+", " ", s)
    return s


def _slugify(s: str) -> str:
    s = _norm_text(s).replace("&", "y").replace(" ", "-")
    s = re.sub(r"[^a-z0-9\-]", "", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "unknown"


def _horizon_days() -> int:
    return int(os.environ.get("CENTROS_CIVICOS_HORIZON_DAYS", str(_DEFAULT_HORIZON_DAYS)))


def _extract_page_starts(first_html: str) -> List[int]:
    soup = BeautifulSoup(first_html, "html.parser")
    starts = {0}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "start=" not in href:
            continue
        m = re.search(r"start=(\d+)", href)
        if m:
            starts.add(int(m.group(1)))
    return sorted(starts)


def _extract_event_urls(list_html: str) -> List[str]:
    soup = BeautifulSoup(list_html, "html.parser")
    urls: Set[str] = set()
    for li in soup.select("li[typeof*='Event'][about]"):
        about = (li.get("about") or "").strip()
        if "/sede/servicio/cultura/evento/" in about:
            if about.startswith("/"):
                about = BASE + about
            urls.add(about.split("?")[0])
    if not urls:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/sede/servicio/cultura/evento/" not in href:
                continue
            if href.startswith("/"):
                href = BASE + href
            urls.add(href.split("?")[0])
    return sorted(urls)


def _facet_values(html: str) -> Set[str]:
    soup = BeautifulSoup(html, "html.parser")
    values: Set[str] = set()

    for a in soup.find_all("a", attrs={"data-href": True}):
        dh = a.get("data-href") or ""
        if "fq=" not in dh:
            continue
        label = a.get_text(" ", strip=True)
        if label:
            values.add(label)
        for token in re.findall(r'"([^"]+)"', urllib.parse.unquote(dh)):
            values.add(token.strip())

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "fq=" not in href:
            continue
        label = a.get_text(" ", strip=True)
        if label:
            values.add(label)
        for token in re.findall(r'"([^"]+)"', urllib.parse.unquote(href)):
            values.add(token.strip())

    return {v for v in values if v}


def _theme_category(facets: Set[str]) -> Optional[Tuple[str, str]]:
    """Return (category, category_slug) for music/theater, else None."""
    nvals = {_norm_text(v) for v in facets}
    is_music = bool(nvals & _MUSIC_THEMES) or any(
        any(t in v for t in _MUSIC_THEMES) for v in nvals
    )
    is_theater = bool(nvals & _THEATER_THEMES) or any("teatro" in v for v in nvals)
    if is_music and not is_theater:
        return "Conciertos en Zaragoza", "conciertos-en-zaragoza"
    if is_theater and not is_music:
        return "Teatro", "teatro"
    if is_music and is_theater:
        if any("concierto" in v or v == "musica" for v in nvals):
            return "Conciertos en Zaragoza", "conciertos-en-zaragoza"
        return "Teatro", "teatro"
    return None


def _is_course_or_workshop(title: str, facets: Set[str]) -> bool:
    nt = _norm_text(title or "")
    if _COURSES_WORKSHOPS_RE.search(nt):
        return True
    joined = " ".join(sorted({_norm_text(v) for v in (facets or set())}))
    return bool(_COURSES_WORKSHOPS_RE.search(joined))


def _parse_dates(start_raw: str, end_raw: Optional[str]) -> Tuple[Optional[date], Optional[date]]:
    try:
        d1 = datetime.fromisoformat(start_raw.replace("Z", "+00:00")).date()
    except Exception:
        try:
            d1 = datetime.strptime(start_raw[:10], "%Y-%m-%d").date()
        except Exception:
            return None, None
    if not end_raw:
        return d1, d1
    try:
        d2 = datetime.fromisoformat(end_raw.replace("Z", "+00:00")).date()
    except Exception:
        try:
            d2 = datetime.strptime(end_raw[:10], "%Y-%m-%d").date()
        except Exception:
            d2 = d1
    return d1, d2


def _parse_time_text(start_raw: str) -> Optional[str]:
    if not start_raw or "T" not in start_raw:
        return None
    m = re.search(r"T(\d{2}):(\d{2})", start_raw)
    if not m:
        return None
    return f"{m.group(1)}:{m.group(2)}"


def _event_from_detail(html: str, detail_url: str) -> Optional[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    event_data = None
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.get_text())
        except Exception:
            continue
        if (
            isinstance(data, dict)
            and data.get("@type") == "Event"
            and data.get("name")
            and data.get("startDate")
        ):
            event_data = data
            break
    if not event_data:
        return None

    facets = _facet_values(html)
    cat = _theme_category(facets)
    if not cat:
        return None

    title = str(event_data.get("name", "")).strip()
    if _is_course_or_workshop(title, facets):
        return None
    title_norm = _norm_text(title)
    if title_norm.startswith("exposicion") or " exposicion " in f" {title_norm} ":
        return None
    nfacets = {_norm_text(v) for v in facets}
    if any("exposicion" in v for v in nfacets):
        return None
    d1, d2 = _parse_dates(event_data.get("startDate"), event_data.get("endDate"))
    if not title or not d1 or not d2:
        return None

    venue = None
    loc = event_data.get("location")
    if isinstance(loc, list) and loc:
        venue = (loc[0] or {}).get("name")
    elif isinstance(loc, dict):
        venue = loc.get("name")
    venue_slug = _slugify(venue) if venue else None
    category, category_slug = cat

    return {
        "title": title,
        "category": category,
        "category_slug": category_slug,
        "venue": venue,
        "venue_slug": venue_slug,
        "date_from": d1,
        "date_to": d2,
        "time_text": _parse_time_text(str(event_data.get("startDate") or "")),
        "price_text": None,
        "price_min_eur": None,
        "detail_url": detail_url,
        "source": SOURCE,
    }


def _overlaps_horizon(e: Dict[str, Any], ref: date, horizon_end: date) -> bool:
    return e["date_to"] >= ref and e["date_from"] <= horizon_end


def _filter_horizon(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ref = date.today()
    end = ref + timedelta(days=_horizon_days())
    out = [e for e in events if _overlaps_horizon(e, ref, end)]
    out.sort(key=lambda x: (x["date_from"], x.get("time_text") or "", x["title"]))
    return out


def _collect_event_urls() -> List[str]:
    first = _fetch(LIST_BASE_URL, LIST_QUERY)
    starts = _extract_page_starts(first)
    if _MAX_LIST_PAGES > 0:
        starts = starts[:_MAX_LIST_PAGES]
    urls: Set[str] = set(_extract_event_urls(first))
    for start in starts:
        if start == 0:
            continue
        html = _fetch(LIST_BASE_URL, {"idPortal": "7", "start": str(start)})
        urls.update(_extract_event_urls(html))
    ordered = sorted(urls)
    if _MAX_DETAIL_IDS > 0:
        ordered = ordered[:_MAX_DETAIL_IDS]
    return ordered


def _fetch_one_detail(url: str) -> Optional[Dict[str, Any]]:
    try:
        html = _fetch(url, timeout=_DETAIL_TIMEOUT)
    except Exception:
        return None
    return _event_from_detail(html, url)


def scrape_events_list() -> List[Dict[str, Any]]:
    urls = _collect_event_urls()
    if not urls:
        return []

    today = date.today()
    horizon_end = today + timedelta(days=_horizon_days())
    events: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    workers = max(1, min(_DETAIL_WORKERS, len(urls)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        future_map = {ex.submit(_fetch_one_detail, u): u for u in urls}
        for fut in as_completed(future_map):
            try:
                ev = fut.result()
            except Exception:
                continue
            if not ev:
                continue
            if not _overlaps_horizon(ev, today, horizon_end):
                continue
            key = ev.get("detail_url") or ""
            if key in seen:
                continue
            seen.add(key)
            events.append(ev)

    events.sort(key=lambda x: (x["date_from"], x.get("time_text") or "", x["title"]))
    return events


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
        events: List[Dict[str, Any]] = []
        for e in payload.get("events") or []:
            e2 = dict(e)
            e2["date_from"] = datetime.strptime(e2["date_from"], "%Y-%m-%d").date()
            e2["date_to"] = datetime.strptime(e2["date_to"], "%Y-%m-%d").date()
            e2.setdefault("source", SOURCE)
            events.append(e2)
        return events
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
        return _filter_horizon(cached)
    try:
        events = scrape_events_list()
    except Exception:
        events = []
    if events:
        _save_cache(events)
        return _filter_horizon(events)
    stale = _load_cache(STALE_TTL_SECONDS) or []
    return _filter_horizon(stale)
