// Clipz Lightweight PWA Service Worker (enables Android Install App + Share-to-Clipz target)
const CACHE_NAME = "clipz-pwa-v1";

self.addEventListener("install", (event) => {
    self.skipWaiting();
});

self.addEventListener("activate", (event) => {
    event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
    // Always pass through API and non-GET requests directly to network
    if (event.request.method !== "GET") return;
    const url = new URL(event.request.url);
    if (url.origin !== self.location.origin) return;
    event.respondWith(
        fetch(event.request).catch(() => caches.match(event.request))
    );
});
