/* Remote Viewing Trainer service worker — network-first with cache
   fallback, so edits to the app show up on reload, and the app still
   works offline after the first load. Bump CACHE to force old caches
   out. Model tarballs are NOT intercepted: voskletto downloads and
   caches them itself, and a 30 MB stream through this worker breaks. */
const CACHE = 'rviewing-v2';
const ASSETS = ['./', './index.html', './manifest.webmanifest', './icon.svg', './lib/voskletto.js'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys =>
    Promise.all(keys.filter(k => k !== CACHE).map(c => caches.delete(k)))));
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  if (e.request.url.endsWith('.tar.gz')) return;   // let voskletto handle models
  e.respondWith(
    fetch(e.request)
      .then(res => {
        // Refresh the cache copy in the background.
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(e.request, copy));
        return res;
      })
      .catch(() => caches.match(e.request, { ignoreSearch: true }))
  );
});
