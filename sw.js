// Eigen bestanden: eerst netwerk (na 4 s de versie uit de cache), dan cache.
// Kaart-, hoogte- en boomtegels: eerst cache, zodat gebieden die je al bekeken hebt
// ook zonder bereik (in de bergen) werken en niet steeds opnieuw over 4G komen.
const C = 'uzk-v16';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('uzk-') && k !== C).map(k => caches.delete(k)))).then(() => self.clients.claim())
));
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || /overpass|nominatim/.test(u.hostname)) return;
  const own = u.origin === location.origin, tile = !own || /\/boom\/\d+\//.test(u.pathname);
  e.respondWith(caches.open(C).then(async c => {
    const hit = await c.match(r);
    if (tile && hit) return hit;
    const net = fetch(own ? new Request(r.url, {cache: 'no-cache'}) : r).then(res => { if (res.ok) c.put(r, res.clone()); return res; });
    if (tile) return net;
    if (!hit) return net;
    return Promise.race([net.catch(() => hit), new Promise(ok => setTimeout(() => ok(hit), 4000))]);
  }));
});
