#!/usr/bin/env python3
"""
One-shot import of zac_feed/eventos.json into a curated SQLite agenda.

Usage:
  ADMIN_EMAIL=... ADMIN_PASSWORD=... \\
  python scripts/import_zac_feed.py --slug alternativa --name "Agenda alternativa"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eventos_app import db as dbmod  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--slug", default="alternativa")
    parser.add_argument("--name", default="Agenda alternativa")
    parser.add_argument(
        "--json",
        default=str(ROOT / "zac_feed" / "eventos.json"),
        help="Path to eventos.json",
    )
    args = parser.parse_args()

    dbmod.init_db()
    agenda = dbmod.get_agenda_by_slug(args.slug)
    if agenda is None:
        agenda_id = dbmod.create_agenda(args.slug, args.name, "curated")
        print(f"Created agenda {args.slug} id={agenda_id}")
    else:
        if agenda["kind"] != "curated":
            print("Agenda exists but is not curated.", file=sys.stderr)
            return 1
        agenda_id = int(agenda["id"])
        print(f"Using existing agenda id={agenda_id}")

    path = Path(args.json)
    if not path.is_file():
        print(f"JSON not found: {path}", file=sys.stderr)
        return 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    events = payload.get("events") if isinstance(payload, dict) else payload
    if not isinstance(events, list):
        print("Invalid JSON shape", file=sys.stderr)
        return 1

    n = 0
    for raw in events:
        if not isinstance(raw, dict):
            continue
        title = (raw.get("title") or "").strip()
        date_from = (raw.get("date_from") or "").strip()
        if not title or not date_from:
            continue
        dbmod.create_event(
            agenda_id,
            {
                "title": title,
                "date_from": date_from,
                "date_to": (raw.get("date_to") or date_from).strip(),
                "time_text": (raw.get("time_text") or "").strip(),
                "venue": (raw.get("venue") or "").strip(),
                "category": (raw.get("category") or "").strip() or "Espectáculos",
                "detail_url": (raw.get("detail_url") or "").strip(),
                "price_text": (raw.get("price_text") or "").strip(),
            },
            created_by=None,
        )
        n += 1
    print(f"Imported {n} events into /{args.slug}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
