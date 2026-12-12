"""
Curated events from a public JSON URL or Google Sheet CSV.

Preferred (self-hosted feed):
  CURATED_EVENTS_JSON_URL=https://belo.elebe.at/ZaC/eventos.json

Google Sheet CSV (optional):
  CURATED_EVENTS_CSV_URL=https://docs.google.com/spreadsheets/d/<ID>/export?format=csv&gid=0

Local fallbacks:
  CURATED_EVENTS_JSON_PATH / data/eventos_curados.json
  CURATED_EVENTS_CSV_PATH  / data/eventos_curados.csv
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache"
CACHE_FILE = CACHE_DIR / "eventos_curados_events.json"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_LOCAL_CSV = DATA_DIR / "eventos_curados.csv"
DEFAULT_LOCAL_JSON = DATA_DIR / "eventos_curados.json"
# Curated feed is edited occasionally; longer TTL keeps cold loads fast.
# Override with CURATED_EVENTS_TTL_SECONDS when updates should appear sooner.
DEFAULT_TTL_SECONDS = 60 * 60
_CACHE_SCHEMA_VERSION = 2

SOURCE = "eventos_curados"
DEFAULT_CATEGORY = "Agenda alternativa"
DEFAULT_CATEGORY_SLUG = "agenda-alternativa"
# Self-hosted curated feed (override with CURATED_EVENTS_JSON_URL if needed).
DEFAULT_JSON_URL = "https://belo.elebe.at/ZaC/eventos.json"

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

_HEADER_ALIASES = {
    "title": {"title", "titulo", "título", "evento", "nombre"},
    "date_from": {
        "date_from",
        "fecha",
        "fecha_inicio",
        "fecha-inicio",
        "desde",
        "inicio",
        "start",
        "start_date",
    },
    "date_to": {
        "date_to",
        "fecha_fin",
        "fecha-fin",
        "hasta",
        "fin",
        "end",
        "end_date",
    },
    "time_text": {"time_text", "hora", "horario", "time", "hora_inicio"},
    "venue": {"venue", "sala", "lugar", "espacio", "local"},
    "venue_slug": {"venue_slug", "sala_slug", "slug_sala"},
    "category": {"category", "categoria", "categoría", "tipo", "disciplina"},
    "category_slug": {"category_slug", "slug_categoria"},
    "detail_url": {
        "detail_url",
        "url",
        "enlace",
        "link",
        "web",
        "instagram",
        "mas_info",
        "más_info",
    },
    "price_text": {"price_text", "precio", "price", "entrada"},
}


def _headers() -> Dict[str, str]:
    return {"User-Agent": _UA, "Accept-Language": "es-ES,es;q=0.9"}


def _slugify(name: str) -> str:
    x = (name or "").lower().strip()
    for a, b in (
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ñ", "n"),
        (" ", "-"),
        ("&", "y"),
    ):
        x = x.replace(a, b)
    x = re.sub(r"[^a-z0-9\-]", "", x)
    x = re.sub(r"-+", "-", x).strip("-")
    return x or "unknown"


def _norm_header(h: str) -> str:
    t = (h or "").strip().lower()
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u")):
        t = t.replace(a, b)
    t = t.replace(" ", "_").replace("-", "_")
    t = re.sub(r"_+", "_", t).strip("_")
    return t


def _map_headers(fieldnames: List[str]) -> Dict[str, str]:
    """Map canonical field → actual CSV header name."""
    by_norm = {_norm_header(h): h for h in fieldnames if h is not None}
    out: Dict[str, str] = {}
    for canon, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            key = _norm_header(alias)
            if key in by_norm:
                out[canon] = by_norm[key]
                break
    return out


def _parse_date(raw: str) -> Optional[date]:
    s = (raw or "").strip()
    if not s:
        return None
    # Excel sometimes emits trailing .0 on numeric-looking cells; strip time part.
    s = s.split(" ")[0].strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    # Google Sheets may export serial-looking dates already as text in locale.
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2})$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y += 2000 if y < 100 else 0
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    return None


def _parse_time(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"\b(\d{1,2})[:hH\.](\d{2})\b", s)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    m = re.search(r"\b(\d{1,2})\s*h\b", s, flags=re.I)
    if m:
        return f"{int(m.group(1)):02d}:00"
    return s[:32] or None


def _cell(row: Dict[str, str], header_map: Dict[str, str], key: str) -> str:
    h = header_map.get(key)
    if not h:
        return ""
    return (row.get(h) or "").strip()


def _row_get(row: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row and row[key] is not None:
            return str(row[key]).strip()
    # Case-insensitive fallback for hand-edited JSON.
    lower = {str(k).strip().lower(): v for k, v in row.items()}
    for key in keys:
        v = lower.get(key.lower())
        if v is not None:
            return str(v).strip()
    return ""


def _event_from_fields(
    *,
    title: str,
    date_from_raw: str,
    date_to_raw: str = "",
    time_raw: str = "",
    venue: str = "",
    venue_slug: str = "",
    category: str = "",
    category_slug: str = "",
    detail_url: str = "",
    price_text: str = "",
) -> Optional[Dict[str, Any]]:
    title = (title or "").strip()
    if not title or title.startswith("#"):
        return None
    d0 = _parse_date(date_from_raw)
    if not d0:
        return None
    d1 = _parse_date(date_to_raw) or d0
    if d1 < d0:
        d0, d1 = d1, d0
    if d1 < date.today():
        return None
    venue_name = (venue or "").strip() or "Agenda alternativa"
    vs = (venue_slug or "").strip() or _slugify(venue_name)
    cat = (category or "").strip() or DEFAULT_CATEGORY
    cs = (category_slug or "").strip() or _slugify(cat)
    return {
        "title": title,
        "category": cat,
        "category_slug": cs,
        "venue": venue_name,
        "venue_slug": vs,
        "date_from": d0,
        "date_to": d1,
        "time_text": _parse_time(time_raw),
        "price_text": (price_text or "").strip() or None,
        "price_min_eur": None,
        "detail_url": (detail_url or "").strip() or None,
        "source": SOURCE,
    }


def _dedupe_sort(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: set[Tuple[str, str, str, str]] = set()
    out: List[Dict[str, Any]] = []
    for e in events:
        key = (
            e["date_from"].isoformat(),
            e.get("time_text") or "",
            e.get("venue_slug") or "",
            _slugify(e.get("title") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    out.sort(
        key=lambda ev: (
            ev["date_from"],
            ev.get("time_text") or "",
            (ev.get("venue") or "").lower(),
            ev["title"].lower(),
        )
    )
    return out


def _normalize_sheet_url(url: str) -> str:
    """
    Accept a normal Sheets link and rewrite to CSV export when possible.
    Keeps an already-valid export / gviz CSV URL as-is.
    """
    u = (url or "").strip()
    if not u:
        return ""
    low = u.lower()
    if "export?format=csv" in low or "tqx=out:csv" in low:
        return u
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", u)
    if not m:
        return u
    sheet_id = m.group(1)
    gid = "0"
    parsed = urlparse(u)
    qs = parse_qs(parsed.query)
    if "gid" in qs and qs["gid"]:
        gid = qs["gid"][0]
    else:
        frag = parsed.fragment or ""
        gm = re.search(r"gid=(\d+)", frag)
        if gm:
            gid = gm.group(1)
    return (
        f"https://docs.google.com/spreadsheets/d/{sheet_id}/export"
        f"?format=csv&gid={gid}"
    )


def parse_events_csv(text: str) -> List[Dict[str, Any]]:
    if not text or not text.strip():
        return []
    # Strip BOM from Excel / Sheets exports.
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []
    header_map = _map_headers(list(reader.fieldnames))
    if "title" not in header_map or "date_from" not in header_map:
        return []

    out: List[Dict[str, Any]] = []
    for row in reader:
        if not row:
            continue
        ev = _event_from_fields(
            title=_cell(row, header_map, "title"),
            date_from_raw=_cell(row, header_map, "date_from"),
            date_to_raw=_cell(row, header_map, "date_to"),
            time_raw=_cell(row, header_map, "time_text"),
            venue=_cell(row, header_map, "venue"),
            venue_slug=_cell(row, header_map, "venue_slug"),
            category=_cell(row, header_map, "category"),
            category_slug=_cell(row, header_map, "category_slug"),
            detail_url=_cell(row, header_map, "detail_url"),
            price_text=_cell(row, header_map, "price_text"),
        )
        if ev:
            out.append(ev)
    return _dedupe_sort(out)


def parse_events_json(payload: Any) -> List[Dict[str, Any]]:
    """
    Accept either:
      {"events": [ {...}, ... ]}
      [ {...}, ... ]
    """
    if isinstance(payload, dict):
        rows = payload.get("events")
        if rows is None:
            rows = payload.get("eventos")
        if not isinstance(rows, list):
            return []
    elif isinstance(payload, list):
        rows = payload
    else:
        return []

    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ev = _event_from_fields(
            title=_row_get(row, "title", "titulo", "título", "evento", "nombre"),
            date_from_raw=_row_get(
                row, "date_from", "fecha", "fecha_inicio", "desde", "start"
            ),
            date_to_raw=_row_get(row, "date_to", "fecha_fin", "hasta", "end"),
            time_raw=_row_get(row, "time_text", "hora", "horario", "time"),
            venue=_row_get(row, "venue", "sala", "lugar", "espacio"),
            venue_slug=_row_get(row, "venue_slug", "sala_slug"),
            category=_row_get(row, "category", "categoria", "categoría", "tipo"),
            category_slug=_row_get(row, "category_slug"),
            detail_url=_row_get(
                row, "detail_url", "url", "enlace", "link", "instagram"
            ),
            price_text=_row_get(row, "price_text", "precio", "price", "entrada"),
        )
        if ev:
            out.append(ev)
    return _dedupe_sort(out)


def _fetch_url_text(url: str) -> Tuple[str, str]:
    r = requests.get(url, headers=_headers(), timeout=15, allow_redirects=True)
    r.raise_for_status()
    ctype = (r.headers.get("content-type") or "").lower()
    text = r.content.decode("utf-8-sig", errors="replace")
    return text, ctype


def _fetch_csv_url(url: str) -> str:
    export_url = _normalize_sheet_url(url)
    text, ctype = _fetch_url_text(export_url)
    if "text/html" in ctype and "<html" in text[:200].lower():
        raise RuntimeError("sheet_not_public_csv")
    return text


def _fetch_json_url(url: str) -> Any:
    text, ctype = _fetch_url_text(url)
    if "text/html" in ctype and "<html" in text[:200].lower():
        raise RuntimeError("json_url_returned_html")
    return json.loads(text)


def _read_local_text(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8-sig")
    except Exception:
        return None


def _json_url() -> str:
    return (os.environ.get("CURATED_EVENTS_JSON_URL") or "").strip() or DEFAULT_JSON_URL


def _configured_sources() -> bool:
    # Default hosted JSON URL is always available unless explicitly disabled.
    if (os.environ.get("CURATED_EVENTS_JSON_URL") or "").strip() == "-":
        pass
    elif _json_url():
        return True
    if (os.environ.get("CURATED_EVENTS_CSV_URL") or "").strip():
        return True
    if (os.environ.get("CURATED_EVENTS_JSON_PATH") or "").strip():
        return True
    if (os.environ.get("CURATED_EVENTS_CSV_PATH") or "").strip():
        return True
    if DEFAULT_LOCAL_JSON.is_file() or DEFAULT_LOCAL_CSV.is_file():
        return True
    return False


def scrape_events() -> List[Dict[str, Any]]:
    # Explicit disable: CURATED_EVENTS_JSON_URL=-
    env_json = (os.environ.get("CURATED_EVENTS_JSON_URL") or "").strip()
    if env_json != "-":
        json_url = env_json or DEFAULT_JSON_URL
        if json_url:
            return parse_events_json(_fetch_json_url(json_url))

    csv_url = (os.environ.get("CURATED_EVENTS_CSV_URL") or "").strip()
    if csv_url:
        return parse_events_csv(_fetch_csv_url(csv_url))

    json_path = (os.environ.get("CURATED_EVENTS_JSON_PATH") or "").strip()
    jp = Path(json_path) if json_path else DEFAULT_LOCAL_JSON
    raw_json = _read_local_text(jp)
    if raw_json is not None:
        return parse_events_json(json.loads(raw_json))

    csv_path = (os.environ.get("CURATED_EVENTS_CSV_PATH") or "").strip()
    cp = Path(csv_path) if csv_path else DEFAULT_LOCAL_CSV
    raw_csv = _read_local_text(cp)
    if raw_csv is None:
        return []
    return parse_events_csv(raw_csv)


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
    """
    Return curated events. If no JSON/CSV source is configured, returns [].

    Unlike other scrapers, this source does not use prefer_stale_cache(): the
    hosted JSON is meant to change without redeploying, so an expired disk
    cache must trigger a live fetch. Stale disk is only a fallback on error.
    """
    ttl = int(
        os.environ.get(
            "CURATED_EVENTS_TTL_SECONDS",
            os.environ.get("EVENT_CACHE_TTL_SECONDS", str(DEFAULT_TTL_SECONDS)),
        )
    )
    from scraper.cache_policy import STALE_TTL_SECONDS, prefer_stale_cache

    if not _configured_sources():
        return []

    # Fresh-by-TTL disk hit (also used by the aggregator's fast warm pass).
    cached = _load_cache(ttl)
    if cached is not None:
        return cached

    # Request path with prefer_stale: still try a quick live fetch first so
    # edits to eventos.json appear without waiting for the warm thread.
    try:
        events = scrape_events()
    except Exception:
        events = []
    if events:
        _save_cache(events)
        return events

    # Network failed → last known good (or empty).
    stale = _load_cache(STALE_TTL_SECONDS)
    if stale is not None:
        return stale
    if prefer_stale_cache():
        return []
    return []
