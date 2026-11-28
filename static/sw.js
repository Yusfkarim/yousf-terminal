// yusf PWA service worker.
// Goals: Chrome installability ("Add to Home screen") + a sane offline shell.
// Never caches /api/* or the opencode slot routes — always network.
const VERSION = 'yusf-pwa-v13';
const SHELL = [
  '/',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/apple-touch-icon.png',
  '/favicon-64.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(VERSION)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const path = url.pathname;

  // API and opencode slots: straight to network, never cached.
  if (/^\/free[1-5](\/|$)/.test(path) || path.startsWith('/desktop/') || path.startsWith('/kilo-desktop/') || path.startsWith('/devin-desktop/') || path.startsWith('/codex-desktop/') || path.startsWith('/codex-web/') || path === '/vnc' || path.startsWith('/api/') || /^\/(oc[1-5]|[A-Za-z0-9_-]{8,})(\/|$)/.test(path)) return;

  // Navigations: network-first; fall back to the cached launcher when offline.
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(VERSION).then((cache) => cache.put('/', copy)).catch(() => {});
          }
          return res;
        })
        .catch(() =>
          caches.match('/').then((cached) => cached || new Response('offline', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }))
        )
    );
    return;
  }

  // Static PWA assets: cache-first, fall back to network.
  if (path.startsWith('/icons/') ||
      path === '/favicon-64.png' || path === '/favicon-32.png' ||
      path === '/manifest.webmanifest') {
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req))
    );
  }
});
