const CACHE_NAME = 'rerun-shell-v46';
const SHELL = ['./', './calendar', './styles.css?v=20261224', './listing.js?v=20261224', './app.js?v=20261224', './manifest.json?v=20261102-logo', './favicon.svg?v=20261102-logo', './app-icon.svg?v=20261102-logo', './assets/rerun-mark.png?v=20261102-logo', './assets/rerun-logo.png?v=20261102-logo'];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then(async (cache) => {
    const results = await Promise.allSettled(SHELL.map((asset) => cache.add(asset)));
    const failed = results.filter((result) => result.status === 'rejected');
    if (failed.length) console.warn(`Rerun shell skipped ${failed.length} unavailable asset(s)`);
  }));
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))));
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const requestUrl = new URL(event.request.url);
  if (event.request.method !== 'GET' || requestUrl.origin !== self.location.origin || requestUrl.pathname.startsWith('/api/') || requestUrl.pathname.startsWith('/img/')) return;
  event.respondWith(fetch(event.request).then((response) => {
    if (response.ok) {
      const copy = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
    }
    return response;
  }).catch(() => caches.match(event.request).then((cached) => cached || caches.match('./'))));
});
