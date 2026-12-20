# Deploy (private server) + Android APK

## 1. Deploy on your own server

Typical setup with gunicorn behind nginx (or Caddy) with HTTPS:

```bash
# from the project directory
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export SECRET_KEY="$(openssl rand -hex 32)"
export ADMIN_EMAIL="you@example.com"
export ADMIN_PASSWORD="choose-a-strong-password"
export PORT=5000
# optional: DATABASE_PATH=/var/lib/eventos/agendas.db
export FLASK_APP=wsgi:create_app

gunicorn --bind 127.0.0.1:$PORT --workers 2 --threads 4 --timeout 180 "app:create_app()"
```

The app **boots after a bare `git pull`**: SQLite schema is created/updated in
`init_db()` even if `flask-sqlalchemy` / `flask-migrate` are not installed.
Optional Migrate packages (uncomment in `requirements.txt`) enable
`flask db migrate` / `flask db upgrade`.

### Update / redeploy

```bash
git pull
source .venv/bin/activate
pip install -r requirements.txt   # recommended when requirements change
# then restart gunicorn / systemd unit linked from Apache
sudo systemctl restart eventos   # your unit name
```


Health check: `GET /healthz`  
City mobile / PWA: `https://YOUR-HOST/zaragoza/m`  
Root `https://YOUR-HOST/` redirects to `/zaragoza/`.
Old mobile URL and printed QR codes (`/m`, `https://eventos.elebe.at/m`) redirect to `/zaragoza/m`.

Proxy TLS to gunicorn (example nginx `proxy_pass http://127.0.0.1:5000`).

Optional env vars:

- `AGGREGATOR_MAX_WORKERS` (default 12)
- `AGGREGATOR_FETCH_TIMEOUT_SECONDS` (default 120)
- `EVENT_CACHE_TTL_SECONDS` — on-disk scraper TTL (default 21600 = 6h)
- `EVENTS_CACHE_TTL_SECONDS` — in-memory aggregate TTL (default 300)
- `CENTROS_CIVICOS_HORIZON_DAYS` (default 90)
- `DATABASE_PATH` — SQLite file for agendas/users/events
- `SECRET_KEY` — Flask sessions (required in production)
- `ADMIN_EMAIL` / `ADMIN_PASSWORD` — seed superadmin on first boot
- `NOTIFY_EMAIL` — default notify address in settings

## 2. Generate the APK with PWABuilder

1. Open [https://www.pwabuilder.com](https://www.pwabuilder.com).
2. Paste your HTTPS URL (the site root).
3. Open **Package for stores** → **Android**.
4. Options recommended:
   - Package ID: `com.cultura.zaragoza`
   - App name: `Cultura Zaragoza`
   - Host: your domain
   - Start URL: `/zaragoza/m` (the old `/m` still redirects)
5. Download the zip (contains `.apk`, `.aab`, and `assetlinks.json`).

### Install APK on the phone

- Enable **Install unknown apps** for your file manager/browser.
- Open the `.apk` from the zip.

### Address bar in the TWA

Copy `assetlinks.json` from the PWABuilder zip into:

`static/.well-known/assetlinks.json`

Redeploy so it is served at:

`https://YOUR-HOST/.well-known/assetlinks.json`

## 3. Script helper

After the site is online:

```bash
./scripts/generate_apk.sh https://YOUR-HOST
```

This calls the PWABuilder Android packaging API and saves the zip under `android-apk/`.
