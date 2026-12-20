/* Minimal service worker: offline shell for the mobile agenda. */
const CACHE = "cultura-zgz-v5";
const PRECACHE = ["/zaragoza/m", "/favicon.png", "/manifest.webmanifest"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Never cache debug/cache-browser or health endpoints.
  if (
    url.pathname === "/json" ||
    url.pathname === "/json/" ||
    url.pathname.startsWith("/json/") ||
    url.pathname.includes("/json/") ||
    url.pathname === "/healthz"
  ) {
    event.respondWith(fetch(req));
    return;
  }

  // Old bookmarks, PWAs and printed QR codes still open /m.
  if (url.pathname === "/m" || url.pathname === "/m/") {
    const dest = new URL("/zaragoza/m", self.location.origin);
    dest.search = url.search;
    event.respondWith(Response.redirect(dest.toString(), 302));
    return;
  }

  // Network-first for agenda HTML/API so filters stay fresh.
  if (
    url.pathname.endsWith("/m") ||
    url.pathname.includes("/api/")
  ) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  event.respondWith(
    caches.match(req).then((cached) => {
      const net = fetch(req)
        .then((res) => {
          if (res.ok && url.protocol.startsWith("http")) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(() => cached);
      return cached || net;
    })
  );
});
