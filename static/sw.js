/**
 * RhymeGuard Home — PWA Service Worker
 *
 * Uses a network-first strategy for static app-shell assets so UI updates
 * propagate immediately while keeping the app installable on iOS/Android.
 * All `/api/` calls intentionally bypass the cache so filter rule changes
 * and Quiet Hours take effect instantaneously.
 */

const CACHE_NAME = "rhymeguard-shell-v3";
const SHELL_ASSETS = [
  "/",
  "/css/app.css",
  "/js/qr.js",
  "/js/app.js",
  "/manifest.json",
  "/icons/icon.svg",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/apple-touch-icon.png"
];

// Pre-cache the core UI shell on install and activate immediately.
self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS))
  );
  self.skipWaiting();
});

// Clean up outdated cache buckets from older app versions.
self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
      )
    )
  );
  self.clients.claim();
});

// Network-first fetch handler for static assets; never cache `/api/` endpoints.
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/")) {
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((resp) => {
        if (resp.ok && event.request.method === "GET") {
          const copy = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
        }
        return resp;
      })
      .catch(() => caches.match(event.request))
  );
});
