// Clipz PWA Service Worker — network-first shell with versioned cache cleanup & uncached installer/update checks
const CACHE_NAME = "clipz-pwa-v11";
const BYPASS_PATHS = new Set(["/app-version.json", "/clipz-android.apk", "/sw.js"]);

self.addEventListener("install", () => {
    self.skipWaiting();
});

self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches
            .keys()
            .then((keys) =>
                Promise.all(
                    keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
                )
            )
            .then(() => self.clients.claim())
    );
});

self.addEventListener("fetch", (event) => {
    if (event.request.method !== "GET") return;
    const url = new URL(event.request.url);
    if (url.origin !== self.location.origin) return;
    if (BYPASS_PATHS.has(url.pathname)) return;
    event.respondWith(
        fetch(event.request).catch(() => caches.match(event.request))
    );
});
