# Eventos (multi-agenda Flask)

Plataforma en Flask para agendas culturales:

- **Ciudades (scrapers):** p. ej. [`/zaragoza/`](https://eventos.elebe.at/zaragoza/) agrega salas y fuentes bajo `scraper/zaragoza/`.
- **Agendas personalizadas:** lectura pública por URL + RSS; edición solo para usuarios asignados por un admin.
- **Raíz** `https://eventos.elebe.at/` → redirección a `/zaragoza/`.

## Instalación

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD
```

## Arranque

```bash
export SECRET_KEY=... ADMIN_EMAIL=admin@example.com ADMIN_PASSWORD='********'
gunicorn --bind 127.0.0.1:5000 --workers 2 --threads 4 --timeout 180 "app:create_app()"
# desarrollo:
python app.py
```

También válido: `gunicorn "wsgi:create_app()"`. El código de la app está en el paquete `eventos_app/`; `app.py` es el entrypoint compatible con el servidor.

## URLs

| Ruta | Uso |
|------|-----|
| `/` | Redirect → `/zaragoza/` |
| `/m` | Redirect → `/zaragoza/m` (enlaces, PWA y QR antiguos) |
| `/zaragoza/` | Agenda scraper (desktop) |
| `/zaragoza/m` | Móvil / PWA |
| `/zaragoza/api/events` | JSON filtrado |
| `/<slug>/` | Agenda personalizada (lectura pública) |
| `/<slug>/rss.xml` | RSS público |
| `/<slug>/editar/` | CRUD (login + membresía) |
| `/admin/` | Superadmin: agendas y usuarios |
| `/admin/propuestas/` | Revisar propuestas pendientes |
| `/admin/aportaciones/` | Editar o retirar aportaciones ya publicadas |
| `/login` | Sesión |
| `/healthz` | Health check |

## SQLite / migraciones

- Fichero por defecto: `data/agendas.db` (gitignored). Override: `DATABASE_PATH`.
- Esquema con **Flask-Migrate**: `export FLASK_APP=wsgi:create_app` y `flask db upgrade`.
- Seed al arranque (idempotente): agenda `zaragoza` (`kind=scraper`) y, si hay `ADMIN_EMAIL` + `ADMIN_PASSWORD`, el superadmin.
- Tras cambiar modelos en `eventos_app/models.py`: `flask db migrate -m "…"` → `flask db upgrade`.

Importar el JSON legado de ZaC:

```bash
python scripts/import_zac_feed.py --slug alternativa --name "Agenda alternativa"
```

## Fuentes Zaragoza

Los scrapers viven en `scraper/zaragoza/`. Compartidos: `scraper/geocode.py`, `scraper/cache_policy.py`.

Variables útiles: `EVENT_CACHE_TTL_SECONDS` (disco, default 6h), `EVENTS_CACHE_TTL_SECONDS` (RAM, default 5m), `AGGREGATOR_MAX_WORKERS`, `CURATED_EVENTS_JSON_URL`, `CODE_UPDATED_AT`.

## Deploy / APK

Ver [DEPLOY.md](DEPLOY.md).

## Legado PHP

La carpeta `zac_feed/` (PHP) está **deprecada**; ver su README.
