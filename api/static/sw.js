/* Posdater service worker.
 *
 * - The app shell (page, CSS, JS, icons) is precached, so the installed app
 *   opens with no network at all.
 * - GET /api/* is network-first with a cache fallback: online you always see
 *   fresh data; offline you see the last list and any post you opened.
 * - Writes (POST/DELETE) are never cached or replayed. Offline they fail and
 *   the page says so, rather than silently acting later.
 */
const VERSION = "posdater-v3";
const SHELL = `${VERSION}-shell`;
const DATA = `${VERSION}-data`;
// app.css/app.js are referenced with a ?v= content hash, so they are cached on
// first use (below) rather than precached under a URL the page never asks for.
const SHELL_FILES = [
  "/",
  "/manifest.webmanifest",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];
// Bound the data cache: post bodies can be large.
const MAX_DATA_ENTRIES = 250;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL).then((c) => c.addAll(SHELL_FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (!key.startsWith(VERSION)) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

async function trim(cacheName, max) {
  const cache = await caches.open(cacheName);
  const keys = await cache.keys();
  for (let i = 0; i < keys.length - max; i++) await cache.delete(keys[i]);
}

async function networkFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  try {
    const response = await fetch(request);
    if (response.ok) {
      cache.put(request, response.clone()).then(() => trim(cacheName, MAX_DATA_ENTRIES));
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) {
      // Tell the page this is a stale copy, so it can say so.
      const headers = new Headers(cached.headers);
      headers.set("X-Posdater-Offline", "1");
      return new Response(cached.body, { status: cached.status, headers });
    }
    return new Response(JSON.stringify({ detail: "You are offline and this was not cached." }), {
      status: 503, headers: { "Content-Type": "application/json", "X-Posdater-Offline": "1" },
    });
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/docs") || url.pathname === "/openapi.json") return;
  // Live progress and the OPML download must never come from a cache.
  if (url.pathname === "/api/refresh/status" || url.pathname === "/api/opml") return;

  if (request.mode === "navigate") {
    // The shell is one page with query-string state; serve it for any of them.
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response.ok && url.pathname === "/") {
          (await caches.open(SHELL)).put("/", response.clone());
        }
        return response;
      } catch {
        return (await caches.match("/")) || Response.error();
      }
    })());
    return;
  }
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(networkFirst(request, DATA));
    return;
  }
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest") {
    // Stale-while-revalidate: instant from cache, refreshed in the background.
    // Versioned URLs (?v=hash) make a new deploy a cache miss, not a stale hit.
    event.respondWith((async () => {
      const cache = await caches.open(SHELL);
      const cached = await cache.match(request);
      const fresh = fetch(request).then((r) => { if (r.ok) cache.put(request, r.clone()); return r; })
                                  .catch(() => cached);
      return cached || fresh;
    })());
  }
});

/* Clicking a "new posts" notification focuses the app instead of opening a second copy. */
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of all) {
      if ("focus" in client) return client.focus();
    }
    return self.clients.openWindow("/");
  })());
});
