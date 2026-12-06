// Eigen bestanden: eerst netwerk, dan cache. Kaart- en hoogtetegels: eerst cache,
// zodat gebieden die je al bekeken hebt ook zonder bereik (in de bergen) werken.
const C = 'uzk-v15';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || /overpass|nominatim/.test(u.hostname)) return;
  const own = u.origin === location.origin;
  e.respondWith(caches.open(C).then(async c => {
    const hit = await c.match(r);
    const net = fetch(own ? new Request(r.url, {cache: 'no-cache'}) : r).then(res => { if (res.ok) c.put(r, res.clone()); return res; });
    if (own) return net.catch(() => hit || Response.error());
    return hit || net;
  }));
});
