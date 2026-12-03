/* Meza & Salt — offline shell.
 *
 * The app is a single page served from "/", so caching the shell means the
 * dashboard still opens on a flaky connection and shows the last data it had.
 * Live data is never cached: /api and /ws always go to the network, so nobody
 * ever reads a stale order or a stale KES balance as if it were current.
 *
 * Static assets use stale-while-revalidate: a returning visitor paints from the
 * cache in a few milliseconds and the fresh copy replaces it in the background.
 * The shell list carries ?v= versions, so a new bundle is a new cache entry.
 */
const CACHE = "ms-shell-v13";
const SHELL = [
  "/",
  "/static/styles.css?v=2026-12-03_v14",
  "/static/theme.css?v=2026-12-03_v14",
  "/static/interactions.css?v=2026-12-03_v14",
  "/static/motion.css?v=2026-12-03_v14",
  "/static/console.css?v=2026-12-03_v14",
  "/static/app.js?v=2026-12-03_v14",
  "/static/manifest.json",
  "/static/icon.svg",
];
const FONT_HOSTS = ["fonts.googleapis.com", "fonts.gstatic.com"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE);
      // one slow asset must not block installing the shell
      await Promise.all(
        SHELL.map((url) => cache.add(new Request(url, { cache: "reload" })).catch(() => {}))
      );
      self.skipWaiting();
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)));
      await self.clients.claim();
    })()
  );
});

/** Serve from cache now, refresh in the background for the next visit. */
async function staleWhileRevalidate(req) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(req);
  const network = fetch(req)
    .then((fresh) => {
      if (fresh && (fresh.ok || fresh.type === "opaque")) cache.put(req, fresh.clone());
      return fresh;
    })
    .catch(() => null);
  return cached || (await network) || Response.error();
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);

  // Live data is truth: never serve it from the cache.
  if (url.origin === location.origin) {
    if (url.pathname.startsWith("/api") || url.pathname === "/ws") return;
  }

  // Web fonts: cache-first keeps the second visit free of network stalls.
  if (FONT_HOSTS.includes(url.hostname)) {
    event.respondWith(staleWhileRevalidate(req));
    return;
  }

  if (url.origin !== location.origin) return;

  if (req.mode === "navigate") {
    event.respondWith(
      (async () => {
        try {
          const fresh = await fetch(req);
          if (fresh.ok) {
            const cache = await caches.open(CACHE);
            cache.put(new Request("/"), fresh.clone());
          }
          return fresh;
        } catch {
          const cached = await caches.match("/");
          return (
            cached ||
            new Response(
              "<!doctype html><meta charset='utf-8'><title>Offline</title>" +
                "<body style='font-family:system-ui;padding:40px;background:#0f0f0f;color:#eee'>" +
                "<h1>You are offline</h1><p>Reconnect and reload to keep working.</p>",
              { headers: { "Content-Type": "text/html; charset=utf-8" } }
            )
          );
        }
      })()
    );
    return;
  }

  event.respondWith(staleWhileRevalidate(req));
});
