# Deploy (private server) + Android APK

## 1. Deploy on your own server

Typical setup with gunicorn behind nginx (or Caddy) with HTTPS:

```bash
# from the project directory
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export PORT=5000
gunicorn --bind 127.0.0.1:$PORT --workers 2 --threads 4 --timeout 180 "app:create_app()"
```

Health check: `GET /healthz`  
Mobile / PWA: `https://YOUR-HOST/m`

Proxy TLS to gunicorn (example nginx `proxy_pass http://127.0.0.1:5000`).

Optional env vars (only if you want to tune):

- `AGGREGATOR_MAX_WORKERS` (default 12)
- `AGGREGATOR_FETCH_TIMEOUT_SECONDS` (default 120)
- `EVENT_CACHE_TTL_SECONDS` (default 3600)
- `CENTROS_CIVICOS_HORIZON_DAYS` (default 90)

## 2. Generate the APK with PWABuilder

1. Open [https://www.pwabuilder.com](https://www.pwabuilder.com).
2. Paste your HTTPS URL (the site root).
3. Open **Package for stores** → **Android**.
4. Options recommended:
   - Package ID: `com.cultura.zaragoza`
   - App name: `Cultura Zaragoza`
   - Host: your domain
   - Start URL: `/m`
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
