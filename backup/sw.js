/* Musify service worker — an app shell cache only. API calls and audio always go to the network. */
const CACHE = 'musify-shell-v27';
const SHELL = [
  '/', '/index.html', '/popout', '/status', '/appimages/icon.png?v=11', '/manifest.webmanifest',
  '/css/app.css?v=16', '/css/popout.css', '/css/404.css', '/css/status.css',
  '/js/theme-init.js', '/js/app.js', '/js/popout.js', '/js/status.js',
  '/assets/index.js', '/assets/popout.js', '/assets/status.js', '/assets/notfound.js',
  '/assets/SiteBackground.js', '/assets/SiteBackground.css',
  '/assets/ElasticSlider.js', '/assets/ElasticSlider.css',
  '/assets/index.css', '/assets/popout.css', '/assets/status.css', '/assets/notfound.css'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  // Live data and audio must never be served from the cache.
  if (url.pathname.startsWith('/api/')) return;

  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).then(res => {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
        return res;
      }).catch(() => caches.match(req).then(hit => hit || caches.match('/index.html')))
    );
    return;
  }

  event.respondWith(
    caches.match(req).then(hit => hit || fetch(req).then(res => {
      if (res.ok && (res.type === 'basic' || res.type === 'default')) {
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(req, copy)).catch(() => {});
      }
      return res;
    }).catch(() => hit))
  );
});
