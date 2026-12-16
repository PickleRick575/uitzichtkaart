"""Offline pakketten maken voor Dronebereik (PMTiles).

Een pakket bestaat uit losse .pmtiles-bestanden met elk één rol:
  <naam>-terrein.pmtiles    grondhoogte, Terrarium-gecodeerd, tegels van 512 px (zoals Mapterhorn)
  <naam>-obstakels.pmtiles  gemeten obstakels op pixelzoom 14 (~6 m in NL, ~4 m in Spanje),
                            tegels van 256 px, PNG: rood = hoogte boven de grond in m (0-255),
                            groen = soort (0 = bomen, 1 = gebouw, ... 11 = obstakel van onbekende soort)
In de app zet je ze met "Pakketten" op het toestel; daarna werken ze zonder internet.

Bronnen:
  terrein  copernicus   Copernicus DEM GLO-30 (~30 m, wereldwijd), van AWS Open Data
           <map>        eigen GeoTIFF's (bv. AHN-maaiveld); worden over Copernicus heen gelegd
  obstakels meta        Meta & WRI boomhoogte (~1 m, wereldwijd, CC BY 4.0), alleen bomen
           geen         geen obstakellaag

Voorbeelden:
  python tools/pakket.py utrecht --punt 52.09,5.12 --straal 15
  python tools/pakket.py nederland --land NL --terrein copernicus --obstakels meta
  python tools/pakket.py test --bbox 5.30,52.05,5.40,52.12 --obstakels geen

Vereist: pip install numpy rasterio pmtiles pillow
"""
import argparse
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import date

import numpy as np
import rasterio
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boomhoogte as bh  # noqa: E402  (Meta-boomhoogte lezen)

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, '..', '.cache')
LANDEN = {  # ruime omhullende per land: [west, zuid, oost, noord]
    'NL': [3.20, 50.70, 7.30, 53.70],
    'BE': [2.50, 49.45, 6.45, 51.55],
    'CH': [5.90, 45.80, 10.55, 47.85],
}
WEBM = 20037508.342789244
CRS3857, CRS4326 = 'EPSG:3857', 'EPSG:4326'
VERSIE = 1


# ---------- tegelrekenwerk (Web Mercator) ----------
def lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    s = math.sin(math.radians(max(min(lat, 85.05), -85.05)))
    x = (lon + 180) / 360 * n
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def tile_range(bbox, z):
    w, s, e, n = bbox
    x0, y0 = lonlat_to_tile(w, n, z)
    x1, y1 = lonlat_to_tile(e, s, z)
    return int(x0), int(y0), int(min(x1, 2 ** z - 1e-9)), int(min(y1, 2 ** z - 1e-9))


def tile_bounds_3857(z, x, y):
    size = 2 * WEBM / 2 ** z
    return -WEBM + x * size, WEBM - (y + 1) * size, -WEBM + (x + 1) * size, WEBM - y * size


def tile_lonlat(z, x, y):
    return transform_bounds(CRS3857, CRS4326, *tile_bounds_3857(z, x, y))


# ---------- bronnen voor het terrein ----------
def download(url, path):
    """Downloadt naar path (met tussenbestand); False als het bestand niet bestaat."""
    if os.path.exists(path):
        return True
    if os.path.exists(path + '.geen'):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for t in range(4):
        try:
            with urllib.request.urlopen(url, timeout=120) as r, open(path + '.deel', 'wb') as fh:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    fh.write(b)
            os.replace(path + '.deel', path)
            return True
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):  # zee: daar heeft Copernicus geen bestand
                open(path + '.geen', 'w').close()
                return False
            err = e
        except Exception as e:  # netwerkfout: even wachten en opnieuw
            err = e
        time.sleep(3 * (t + 1))
    raise RuntimeError(f'downloaden mislukt: {url} ({err})')


class Copernicus:
    """Copernicus DEM GLO-30: één GeoTIFF per graad, rechtstreeks van AWS Open Data."""
    naam = 'Copernicus DEM GLO-30 (© DLR e.V. 2010-2014 en © Airbus Defence and Space GmbH 2014-2018, geleverd onder COPERNICUS door de Europese Unie en ESA)'
    res = 30

    def __init__(self):
        self.open = {}

    def files(self, bbox):
        w, s, e, n = bbox
        out = []
        for la in range(math.floor(s), math.ceil(n)):
            for lo in range(math.floor(w), math.ceil(e)):
                ns, ew = ('N' if la >= 0 else 'S'), ('E' if lo >= 0 else 'W')
                stem = f'Copernicus_DSM_COG_10_{ns}{abs(la):02d}_00_{ew}{abs(lo):03d}_00_DEM'
                path = os.path.join(CACHE, 'copernicus', stem + '.tif')
                if download(f'https://copernicus-dem-30m.s3.amazonaws.com/{stem}/{stem}.tif', path):
                    out.append(path)
        return out

    def prepare(self, bbox):
        self.paths = self.files(bbox)
        print(f'  Copernicus: {len(self.paths)} bestand(en) van 1°')

    def datasets(self, ll):
        w, s, e, n = ll
        for p in self.paths:
            ds = self.open.get(p) or self.open.setdefault(p, rasterio.open(p))
            b = ds.bounds
            if b.left < e and b.right > w and b.bottom < n and b.top > s:
                yield ds


class GeoTiffMap:
    """Alle GeoTIFF's in een map (bv. AHN-kaartbladen), in welke projectie dan ook."""
    def __init__(self, folder):
        self.folder = folder
        self.naam = os.path.basename(os.path.normpath(folder))
        self.open = {}

    def prepare(self, bbox):
        self.index = []
        for f in sorted(os.listdir(self.folder)):
            if f.lower().endswith(('.tif', '.tiff')):
                p = os.path.join(self.folder, f)
                with rasterio.open(p) as ds:
                    self.index.append((p, transform_bounds(ds.crs, CRS4326, *ds.bounds)))
                    self.res = abs(ds.transform.a) * (1 if ds.crs.is_projected else 111320)
        print(f'  {self.naam}: {len(self.index)} GeoTIFF(s), ~{self.res:g} m')

    def datasets(self, ll):
        w, s, e, n = ll
        for p, (bw, bs, be, bn) in self.index:
            if bw < e and be > w and bs < n and bn > s:
                yield self.open.get(p) or self.open.setdefault(p, rasterio.open(p))


def warp(sources, z, x, y, size, resampling):
    """Hoogtes voor één tegel: bronnen in volgorde, latere bronnen overschrijven waar ze data hebben."""
    dst = np.full((size, size), np.nan, np.float32)
    tr = from_bounds(*tile_bounds_3857(z, x, y), size, size)
    ll = tile_lonlat(z, x, y)
    for src in sources:
        for ds in src.datasets(ll):
            tmp = np.full((size, size), np.nan, np.float32)
            reproject(rasterio.band(ds, 1), tmp, src_nodata=ds.nodata, dst_transform=tr, dst_crs=CRS3857,
                      dst_nodata=np.nan, resampling=resampling)
            ok = ~np.isnan(tmp) & (tmp > -1000) & (tmp < 9000)
            dst[ok] = tmp[ok]
    return dst


def terrarium(h):
    v = np.clip(np.nan_to_num(h, nan=0.0) + 32768.0, 0, 65535.99)
    r = np.floor(v / 256)
    g = np.floor(v - r * 256)
    b = np.floor((v - np.floor(v)) * 256)
    return np.dstack([r, g, b]).astype(np.uint8)


def encode(rgb, fmt):
    buf = io.BytesIO()
    im = Image.fromarray(rgb, 'RGB')
    if fmt == 'webp':
        im.save(buf, 'WEBP', lossless=True, quality=100, method=4)
    else:
        im.save(buf, 'PNG', optimize=False, compress_level=6)
    return buf.getvalue()


def header(tile_type, bbox, minz, maxz):
    w, s, e, n = bbox
    return {
        'tile_type': tile_type, 'tile_compression': Compression.NONE,
        'min_lon_e7': int(w * 1e7), 'min_lat_e7': int(s * 1e7), 'max_lon_e7': int(e * 1e7), 'max_lat_e7': int(n * 1e7),
        'center_zoom': minz, 'center_lon_e7': int((w + e) / 2 * 1e7), 'center_lat_e7': int((s + n) / 2 * 1e7),
        'min_zoom': minz, 'max_zoom': maxz,
    }


def progress(label, done, total, t0):
    el = time.time() - t0
    print(f'\r  {label}: {done}/{total} tegels ({el:.0f} s, nog ~{el / max(done, 1) * (total - done):.0f} s)   ', end='', flush=True)


def build_terrain(naam, bbox, sources, minz, maxz, fmt, prec, out):
    for s in sources:
        s.prepare(bbox)
    if maxz is None:  # zo fijn als de fijnste bron, niet fijner (de app vergroot zelf verder)
        res = min(s.res for s in sources)
        lat = (bbox[1] + bbox[3]) / 2
        maxz = max(minz, math.ceil(math.log2(math.cos(math.radians(lat)) * 2 * WEBM / (512 * res))))
        print(f'  hoogste zoom {maxz} (~{math.cos(math.radians(lat)) * 2 * WEBM / (512 * 2 ** maxz):.1f} m per pixel)')
    jobs = []
    for z in range(minz, maxz + 1):
        x0, y0, x1, y1 = tile_range(bbox, z)
        jobs += [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    jobs.sort(key=lambda t: zxy_to_tileid(*t))  # PMTiles schrijft het snelst in tegel-id-volgorde
    path = os.path.join(out, f'{naam}-terrein.pmtiles')
    t0, n = time.time(), 0
    with open(path + '.deel', 'wb') as fh:
        wr = Writer(fh)
        for i, (z, x, y) in enumerate(jobs):
            h = warp(sources, z, x, y, 512, Resampling.bilinear if z == maxz else Resampling.average)
            if not np.isnan(h).all():
                h = np.round(h / prec) * prec  # comprimeert veel beter, ruim binnen de nauwkeurigheid
                wr.write_tile(zxy_to_tileid(z, x, y), encode(terrarium(h), fmt))
                n += 1
            if i % 20 == 0 or i == len(jobs) - 1:
                progress('terrein', i + 1, len(jobs), t0)
        meta = {'name': f'{naam} terrein', 'attribution': '; '.join(s.naam for s in sources),
                'uzk': {'rol': 'terrein', 'pakket': naam, 'versie': VERSIE, 'encoding': 'terrarium', 'tilesize': 512,
                        'precisie_m': prec, 'bron': [s.naam for s in sources], 'datum': date.today().isoformat()}}
        wr.finalize(header(TileType.WEBP if fmt == 'webp' else TileType.PNG, bbox, minz, maxz), meta)
    os.replace(path + '.deel', path)
    print(f'\n  {path}: {n} tegels, {os.path.getsize(path) / 1e6:.1f} MB')


# ---------- obstakels ----------
OZ = 14


def build_obstacles_meta(naam, bbox, out):
    """Meta & WRI boomhoogte, per tegel het hoogste van 8 x 8 bronpixels (zoals boomhoogte.py)."""
    x0, y0, x1, y1 = tile_range(bbox, OZ)
    per = 2 ** (OZ - bh.QZ)
    files = {}
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            files.setdefault((tx // per, ty // per), []).append((tx, ty))
    total = sum(len(v) for v in files.values())
    tiles = {}  # tegel-id -> png; lege tegels worden niet bewaard (betekent: gemeten, geen obstakel)
    t0, done = time.time(), 0
    for (fx, fy), lst in files.items():
        url = bh.SRC.format(q=bh.quadkey(fx, fy, bh.QZ))
        info = bh.strips(url)
        if info is None:
            done += len(lst)
            continue
        offs, cnts, pred = info
        want = set(lst)
        ux0 = min(t[0] for t in lst) - fx * per
        ux1 = max(t[0] for t in lst) - fx * per + 1
        uy0 = min(t[1] for t in lst) - fy * per
        uy1 = max(t[1] for t in lst) - fy * per + 1
        for uy in range(uy0, uy1):
            r0 = uy * 256 * bh.F
            blk = bh.rows(url, offs, cnts, pred, r0, r0 + 256 * bh.F, ux0 * 256 * bh.F, ux1 * 256 * bh.F)
            pooled = blk.reshape(256, bh.F, -1, bh.F).max(axis=(1, 3))
            for ux in range(ux0, ux1):
                tx, ty = fx * per + ux, fy * per + uy
                if (tx, ty) not in want:
                    continue
                hgt = np.ascontiguousarray(pooled[:, (ux - ux0) * 256:(ux - ux0 + 1) * 256])
                if hgt.max() > 1:
                    rgb = np.dstack([hgt, np.zeros_like(hgt), np.zeros_like(hgt)])  # groen 0 = bomen
                    tiles[zxy_to_tileid(OZ, tx, ty)] = encode(rgb, 'png')
                done += 1
            progress('obstakels (bomen)', done, total, t0)
    path = os.path.join(out, f'{naam}-obstakels.pmtiles')
    with open(path + '.deel', 'wb') as fh:
        wr = Writer(fh)
        for tid in sorted(tiles):
            wr.write_tile(tid, tiles[tid])
        meta = {'name': f'{naam} obstakels', 'attribution': 'Boomhoogte: Meta & WRI High Resolution Canopy Height v1 (CC BY 4.0)',
                'uzk': {'rol': 'obstakels', 'pakket': naam, 'versie': VERSIE, 'tilesize': 256, 'soorten': 'groen: 0 bomen, 1-10 zoals de app, 11 onbekend',
                        'bron': ['Meta & WRI High Resolution Canopy Height v1'], 'datum': date.today().isoformat()}}
        wr.finalize(header(TileType.PNG, bbox, OZ, OZ), meta)
    os.replace(path + '.deel', path)
    print(f'\n  {path}: {len(tiles)} tegels met obstakels (van {total}), {os.path.getsize(path) / 1e6:.1f} MB')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('naam')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--bbox', help='west,zuid,oost,noord in graden')
    g.add_argument('--punt', help='lat,lon van het midden (met --straal)')
    g.add_argument('--land', choices=sorted(LANDEN), help='een heel land')
    ap.add_argument('--straal', type=float, default=10, help='km rond --punt (standaard 10)')
    ap.add_argument('--terrein', default='copernicus', help='copernicus, een map met GeoTIFFs, of beide met komma (latere gaat voor); "geen" slaat over')
    ap.add_argument('--terrein-zoom', type=int, help='hoogste zoom (512 px-tegels): 11 ≈ 24 m, 12 ≈ 12 m, 13 ≈ 6 m, 14 ≈ 3 m in NL; standaard passend bij de bron')
    ap.add_argument('--precisie', type=float, default=0.25, help='hoogtes afronden op zoveel meter (standaard 0,25)')
    ap.add_argument('--terrein-min', type=int, default=6, help='laagste zoom (standaard 6)')
    ap.add_argument('--formaat', choices=['webp', 'png'], default='webp')
    ap.add_argument('--obstakels', default='meta', choices=['meta', 'geen'])
    ap.add_argument('--uit', default=os.path.join(HERE, '..', 'pakketten'))
    a = ap.parse_args()

    if a.land:
        bbox = LANDEN[a.land]
    elif a.punt:
        lat, lon = (float(v) for v in a.punt.replace(' ', '').split(','))
        dlat, dlon = a.straal / 110.574, a.straal / (111.320 * math.cos(math.radians(lat)))
        bbox = [lon - dlon, lat - dlat, lon + dlon, lat + dlat]
    else:
        bbox = [float(v) for v in a.bbox.split(',')]
    bbox = [round(v, 5) for v in bbox]
    os.makedirs(a.uit, exist_ok=True)
    print(f'Pakket "{a.naam}", gebied {bbox}')
    if a.terrein != 'geen':
        srcs = [Copernicus() if s == 'copernicus' else GeoTiffMap(s) for s in a.terrein.split(',')]
        build_terrain(a.naam, bbox, srcs, a.terrein_min, a.terrein_zoom, a.formaat, a.precisie, a.uit)
    if a.obstakels == 'meta':
        build_obstacles_meta(a.naam, bbox, a.uit)
    print('Klaar. Zet de .pmtiles-bestanden in de app via Pakketten → Bestand kiezen.')


if __name__ == '__main__':
    main()
