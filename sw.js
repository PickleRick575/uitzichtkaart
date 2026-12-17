// Eigen bestanden: eerst netwerk (na 4 s de versie uit de cache), dan cache.
// De app zelf staat vanaf de installatie in de cache, zodat hij ook zonder internet opstart.
// Kaart-, hoogte- en boomtegels: eerst cache, zodat gebieden die je al bekeken hebt
// ook zonder bereik (in de bergen) werken en niet steeds opnieuw over 4G komen.
// Pakketbestanden (.pmtiles) gaan er niet in: die bewaart de app zelf, anders staan ze er dubbel.
const C = 'uzk-v16', APP = 'uzk-app-3';
const FONTS = ['Noto Sans Medium', 'Noto Sans Regular', 'Noto Sans Italic'].flatMap(f => ['0-255', '256-511', '8192-8447'].map(r => `fonts/${f}/${r}.pbf`));
const SHELL = ['./', 'index.html', 'manifest.webmanifest', 'icon.svg', 'lib/maplibre-gl.js', 'lib/maplibre-gl.css', 'lib/mgrs.min.js', 'lib/pmtiles.js', 'lib/basemaps.js',
  'sprites/light.json', 'sprites/light.png', 'sprites/light@2x.json', 'sprites/light@2x.png', 'boom/gebieden.json', ...FONTS];
self.addEventListener('install', e => e.waitUntil(
  caches.open(APP).then(c => Promise.all(SHELL.map(u => c.add(new Request(u, {cache: 'no-cache'})).catch(() => {})))).then(() => self.skipWaiting())
));
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith('uzk-') && k !== C && k !== APP).map(k => caches.delete(k)))).then(() => self.clients.claim())
));
self.addEventListener('fetch', e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== 'GET' || /overpass|nominatim/.test(u.hostname) || /\.pmtiles$/i.test(u.pathname) || r.headers.has('range')) return;
  const own = u.origin === location.origin, tile = !own || /\/boom\/\d+\//.test(u.pathname);
  e.respondWith(caches.open(own && !tile ? APP : C).then(async c => {
    const hit = await c.match(r, {ignoreSearch: own && !tile});
    if (tile && hit) return hit;
    const net = fetch(own ? new Request(r.url, {cache: 'no-cache'}) : r).then(res => { if (res.ok) c.put(r, res.clone()).catch(() => {}); return res; });
    if (tile) return net;
    if (!hit) return net;
    return Promise.race([net.catch(() => hit), new Promise(ok => setTimeout(() => ok(hit), 4000))]);
  }));
});
