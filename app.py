"""
WSGI / CLI entry used by the server (gunicorn "app:create_app()").

Implementation lives in the `eventos_app` package.
"""

from __future__ import annotations

import os

from eventos_app import create_app

__all__ = ["create_app"]


if __name__ == "__main__":
    # Load .env first so HOST/PORT/DEBUG apply when running `python app.py`.
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.isfile(env_path):
        try:
            with open(env_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    val = val.strip().strip("'").strip('"')
                    if key and key not in os.environ:
                        os.environ[key] = val
        except OSError:
            pass

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    # Local `python app.py` defaults to reloader on; set DEBUG=0 to disable.
    debug = os.environ.get("DEBUG", "1").strip().lower() not in ("0", "false", "no")

    application = create_app()
    application.run(host=host, port=port, debug=debug)
