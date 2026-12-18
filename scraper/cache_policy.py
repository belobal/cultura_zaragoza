"""Request vs refresh policy for on-disk event caches.

Within TTL and with upcoming events → reuse disk.
Expired or past-only → scrape again.

Past-only caches are never reused: they hide rooms that still have programme
online (e.g. El Sótano Mágico) and make the venue filter look empty.

force_cache_refresh() forces scrapers past any short-circuit that still checks
prefer_stale_cache() (legacy helpers / curated source).

prefer_disk_only() loads whatever is on disk (even past TTL) and avoids
treating a miss as “go scrape” — used on app boot / cold memory fill.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Callable, Dict, Iterator, List, Optional

_state = threading.local()

# Default on-disk TTL for scrapers (override with EVENT_CACHE_TTL_SECONDS).
DEFAULT_DISK_TTL_SECONDS = 6 * 60 * 60  # 6 hours

# Larger than any realistic cache age; used to re-read disk ignoring TTL
# after a failed live scrape (last-resort fallback).
STALE_TTL_SECONDS = 10**9


def prefer_stale_cache() -> bool:
    """True only when not forcing a live refresh (legacy short-circuit hook)."""
    return not getattr(_state, "force_refresh", False)


def disk_only_mode() -> bool:
    """True when boot/cold-fill should use disk and skip live scrapes."""
    return bool(getattr(_state, "disk_only", False))


@contextmanager
def force_cache_refresh() -> Iterator[None]:
    """Temporarily force scrapers to hit the network."""
    prev = getattr(_state, "force_refresh", False)
    prev_disk = getattr(_state, "disk_only", False)
    _state.force_refresh = True
    _state.disk_only = False
    try:
        yield
    finally:
        _state.force_refresh = prev
        _state.disk_only = prev_disk


@contextmanager
def prefer_disk_only() -> Iterator[None]:
    """Use on-disk caches even if TTL expired; do not force a network scrape."""
    prev = getattr(_state, "disk_only", False)
    prev_force = getattr(_state, "force_refresh", False)
    _state.disk_only = True
    _state.force_refresh = False
    try:
        yield
    finally:
        _state.disk_only = prev
        _state.force_refresh = prev_force


def _as_date(v: Any) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return datetime.strptime(v[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def has_upcoming_events(events: Optional[List[Dict[str, Any]]]) -> bool:
    """True if any event ends today or later."""
    if not events:
        return False
    today = date.today()
    for e in events:
        dt = _as_date(e.get("date_to")) or _as_date(e.get("date_from"))
        if dt is not None and dt >= today:
            return True
    return False


def get_disk_events(
    load_cache: Callable[..., Optional[List[Dict[str, Any]]]],
    ttl_seconds: int,
) -> Optional[List[Dict[str, Any]]]:
    """
    Return disk cache when it is still within TTL and has upcoming events.

    Expired, empty, or past-only → None so the caller scrapes again.
    When force_cache_refresh() is active, always return None.
    When prefer_disk_only() is active, return any on-disk list (ignore TTL).
    """
    if not prefer_stale_cache():
        return None

    if disk_only_mode():
        # Accept whatever is on disk (including past-only). Return [] on miss so
        # callers that check `is not None` do not fall through to a live scrape.
        try:
            cached = load_cache(STALE_TTL_SECONDS)
        except TypeError:
            cached = load_cache(STALE_TTL_SECONDS, ignore_ttl=True)  # type: ignore[call-arg]
        return cached if cached is not None else []

    cached = load_cache(ttl_seconds)
    if cached is not None and has_upcoming_events(cached):
        return cached
    return None
