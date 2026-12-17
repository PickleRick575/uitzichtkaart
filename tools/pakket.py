"""Offline pakketten maken voor Dronebereik (PMTiles).

Een pakket bestaat uit losse .pmtiles-bestanden met elk één rol:
  <naam>-terrein.pmtiles    grondhoogte, Terrarium-gecodeerd, tegels van 512 px (zoals Mapterhorn)
  <naam>-obstakels.pmtiles  gemeten obstakels op pixelzoom 14 (~6 m in NL, ~4 m in Spanje),
                            tegels van 256 px, PNG: rood = hoogte boven de grond in m (0-255),
                            groen = soort (0 = bomen, 1 = gebouw, ... 11 = obstakel van onbekende soort)
In de app zet je ze met "Pakketten" op het toestel; daarna werken ze zonder internet.

Bronnen:
  terrein  copernicus   Copernicus DEM GLO-30 (~30 m, wereldwijd), van AWS Open Data
           ahn          AHN-maaiveld (Nederland, 4 m), over Copernicus heen; gaten onder gebouwen opgevuld
           <map>        eigen GeoTIFF's; worden over Copernicus heen gelegd
  obstakels meta        Meta & WRI boomhoogte (~1 m, wereldwijd, CC BY 4.0), alleen bomen
           ahn          AHN (Nederland): oppervlak min maaiveld, bomen én gebouwen, plus masten en
                        windturbines uit OpenStreetMap
           geen         geen obstakellaag

Voorbeelden:
  python tools/pakket.py utrecht --punt 52.09,5.12 --straal 15
  python tools/pakket.py nederland --land NL --terrein ahn --obstakels ahn
  python tools/pakket.py utrecht --punt 52.09,5.12 --straal 15 --terrein ahn --obstakels ahn
  python tools/pakket.py test --bbox 5.30,52.05,5.40,52.12 --obstakels geen

Vereist: pip install numpy rasterio pmtiles pillow
"""
import argparse
import gzip
import concurrent.futures as cf
import io
import json
import math
import os
import sys
import threading
import time
import warnings
import urllib.parse
import urllib.request
from datetime import date

import numpy as np
import rasterio
from rasterio.fill import fillnodata
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds
from PIL import Image
from pmtiles.tile import Compression, TileType, deserialize_directory, deserialize_header, find_tile, zxy_to_tileid
from pmtiles.writer import Writer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boomhoogte as bh  # noqa: E402  (Meta-boomhoogte lezen)

warnings.filterwarnings('ignore', category=RuntimeWarning)  # lege stukken (zee) geven 'All-NaN slice'
HERE = os.path.dirname(os.path.abspath(__file__))
THREADS = 8  # tegels tegelijk; elke draad heeft eigen bestandshandles (GDAL deelt die niet)


class Bron:
    """Basis voor een hoogtebron: open bestanden per draad."""
    def handle(self, key, opener):
        tl = self.__dict__.setdefault('_tl', threading.local())
        c = tl.__dict__.setdefault('c', {})
        if key not in c:
            try:
                c[key] = opener()
            except rasterio.errors.RasterioIOError:  # bestaat niet (zee)
                c[key] = None
        return c[key]

CACHE = os.path.join(HERE, '..', '.cache')
LANDEN = {  # ruime omhullende per land: [west, zuid, oost, noord]
    'NL': [3.20, 50.70, 7.30, 53.70],
    'BE': [2.50, 49.45, 6.45, 51.55],
    'CH': [5.90, 45.80, 10.55, 47.85],
}
WEBM = 20037508.342789244
CRS3857, CRS4326 = 'EPSG:3857', 'EPSG:4326'
VERSIE = 1
LEEG = -9999.0  # vulwaarde bij het opvullen van gaten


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


class Copernicus(Bron):
    """Copernicus DEM GLO-30: één GeoTIFF per graad, rechtstreeks van AWS Open Data."""
    naam = 'Copernicus DEM GLO-30 (© DLR e.V. 2010-2014 en © Airbus Defence and Space GmbH 2014-2018, geleverd onder COPERNICUS door de Europese Unie en ESA)'
    res = 30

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
            ds = self.handle(p, lambda: rasterio.open(p))
            b = ds.bounds
            if b.left < e and b.right > w and b.bottom < n and b.top > s:
                yield ds


class GeoTiffMap(Bron):
    """Alle GeoTIFF's in een map (bv. AHN-kaartbladen), in welke projectie dan ook."""
    def __init__(self, folder):
        self.folder = folder
        self.naam = os.path.basename(os.path.normpath(folder))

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
                yield self.handle(p, lambda: rasterio.open(p))


AHN_URL = 'https://service.pdok.nl/rws/actueel-hoogtebestand-nederland/atom/downloads/{k}_05m/{p}_{blad}.tif'
AHN_IDX = 'https://service.pdok.nl/rws/actueel-hoogtebestand-nederland/atom/downloads/dtm_05m/kaartbladindex.json'


class AHN(Bron):
    """AHN via PDOK: kaartbladen van 0,5 m als Cloud Optimized GeoTIFF. We lezen alleen een grovere
    versie die in het bestand zit (niveau 0 = 1 m, 1 = 2 m, 2 = 4 m, gemiddeld), met range-verzoeken."""
    naam = 'AHN (Actueel Hoogtebestand Nederland, CC0), via PDOK'

    def __init__(self, soort, niveau, vul=False):
        self.soort, self.niveau, self.vul = soort, niveau, vul
        self.res = 0.5 * 2 ** (niveau + 1)

    def prepare(self, bbox):
        path = os.path.join(CACHE, 'ahn', 'kaartbladindex.json')
        download(AHN_IDX, path)
        with open(path, encoding='utf-8') as fh:
            idx = json.load(fh)
        w, s, e, n = bbox
        self.index = []
        for f in idx['features']:
            xs = [c[0] for c in f['geometry']['coordinates'][0]]
            ys = [c[1] for c in f['geometry']['coordinates'][0]]
            bw, bs, be, bn = transform_bounds('EPSG:28992', CRS4326, min(xs), min(ys), max(xs), max(ys))
            if bw < e and be > w and bs < n and bn > s:
                blad = f['properties']['kaartbladNr'].split('_', 1)[1]
                url = AHN_URL.format(k=self.soort, p='M' if self.soort == 'dtm' else 'R', blad=blad)
                self.index.append((url, (bw, bs, be, bn)))
        print(f'  AHN {self.soort.upper()} {self.res:g} m: {len(self.index)} kaartblad(en)')

    def datasets(self, ll):
        w, s, e, n = ll
        for url, (bw, bs, be, bn) in self.index:
            if bw < e and be > w and bs < n and bn > s:
                ds = self.handle(url, lambda: rasterio.open('/vsicurl/' + url, overview_level=self.niveau))
                if ds is not None:
                    yield ds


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
            if getattr(src, 'vul', False) and ok.any() and not ok.all():  # gaten onder gebouwen opvullen
                tmp = fillnodata(np.where(ok, tmp, LEEG).astype(np.float32), mask=ok.astype(np.uint8), max_search_distance=25)
                ok = tmp > LEEG + 1  # wat te ver van gemeten grond ligt (groot water) blijft van de vorige bron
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
    def work(job):
        z, x, y = job
        h = warp(sources, z, x, y, 512, Resampling.bilinear if z == maxz else Resampling.average)
        if np.isnan(h).all():
            return None
        h = np.round(h / prec) * prec  # comprimeert veel beter, ruim binnen de nauwkeurigheid
        return encode(terrarium(h), fmt)
    with open(path + '.deel', 'wb') as fh, cf.ThreadPoolExecutor(THREADS) as ex:
        wr = Writer(fh)
        for i, ((z, x, y), data) in enumerate(zip(jobs, ex.map(work, jobs))):
            if data:
                wr.write_tile(zxy_to_tileid(z, x, y), data)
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


# ---------- obstakels uit AHN: oppervlak (DSM) min maaiveld (DTM) ----------
KIND_OSM = [  # (sleutel, waarde, soortcode in de app, standaardhoogte)
    ('power', 'tower', 2, 35), ('power', 'pole', 3, 12), ('man_made', 'mast', 4, 40), ('man_made', 'communications_tower', 4, 120),
    ('man_made', 'tower', 5, 25), ('man_made', 'chimney', 6, 40), ('man_made', 'water_tower', 7, 25), ('generator:source', 'wind', 8, 150),
    ('aerialway', 'pylon', 9, 15)]


def osm_masts(bbox):
    """Masten, torens en windturbines als punten uit OpenStreetMap (Overpass). Dunne masten vallen
    in AHN op 2 m weg; deze worden er als één cel met de juiste hoogte in gezet."""
    w, s, e, n = bbox
    b = f'({s},{w},{n},{e})'
    q = (f'[out:json][timeout:300];(node["power"~"^(tower|pole)$"]{b};node["man_made"~"^(mast|tower|chimney|water_tower|communications_tower)$"]{b};'
         f'node["generator:source"="wind"]{b};node["aerialway"="pylon"]{b};);out;')
    for t in range(3):
        try:
            req = urllib.request.Request('https://overpass-api.de/api/interpreter', data=('data=' + urllib.parse.quote(q)).encode(),
                                         headers={'User-Agent': 'dronebereik-pakket'})
            with urllib.request.urlopen(req, timeout=330) as r:
                els = json.load(r).get('elements', [])
            break
        except Exception as ex:
            print(f'  Overpass: {ex}, opnieuw…')
            time.sleep(20 * (t + 1))
    else:
        print('  Overpass niet bereikbaar: geen extra masten')
        return []
    out = []
    for el in els:
        tg = el.get('tags', {})
        for k, v, code, d in KIND_OSM:
            if tg.get(k) == v:
                try:
                    h = float(str(tg.get('height', '')).replace(',', '.').split()[0].rstrip('m'))
                except ValueError:
                    h = 0
                if code == 8 and h > 0:
                    try:
                        h += float(str(tg.get('rotor:diameter', '0')).split()[0]) / 2
                    except ValueError:
                        pass
                out.append((el['lon'], el['lat'], code, min(255, round(h if h > 0 else d))))
                break
    print(f'  OpenStreetMap: {len(out)} masten, torens en windturbines')
    return out


def build_obstacles_ahn(naam, bbox, out, masten=True):
    dsm, dtm = AHN('dsm', 1), AHN('dtm', 1)  # 2 m
    dsm.prepare(bbox)
    dtm.prepare(bbox)
    pts = osm_masts(bbox) if masten else []
    by_tile = {}
    for lon, lat, code, h in pts:
        fx, fy = lonlat_to_tile(lon, lat, OZ)
        by_tile.setdefault((int(fx), int(fy)), []).append((int((fx % 1) * 256), int((fy % 1) * 256), code, h))
    x0, y0, x1, y1 = tile_range(bbox, OZ)
    jobs = sorted(((x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)), key=lambda t: zxy_to_tileid(OZ, *t))
    P, F3 = 16, 3  # rand rond de tegel (tegen naden bij het opvullen), 3 x 3 rekenpixels per uitvoerpixel (~2 m)
    path = os.path.join(out, f'{naam}-obstakels.pmtiles')
    t0, n = time.time(), 0
    def work(job):
        x, y = job
        bx0, by0, bx1, by1 = tile_bounds_3857(OZ, x, y)
        px = (bx1 - bx0) / 256
        size = (256 + 2 * P) * F3
        tr = from_bounds(bx0 - P * px, by0 - P * px, bx1 + P * px, by1 + P * px, size, size)
        ll = transform_bounds(CRS3857, CRS4326, bx0 - P * px, by0 - P * px, bx1 + P * px, by1 + P * px)
        a_s, a_t = np.full((size, size), np.nan, np.float32), np.full((size, size), np.nan, np.float32)
        for src, arr in ((dsm, a_s), (dtm, a_t)):
            for ds in src.datasets(ll):
                tmp = np.full((size, size), np.nan, np.float32)
                reproject(rasterio.band(ds, 1), tmp, src_nodata=ds.nodata, dst_transform=tr, dst_crs=CRS3857, dst_nodata=np.nan, resampling=Resampling.nearest)
                ok = ~np.isnan(tmp) & (tmp > -100) & (tmp < 1000)
                arr[ok] = tmp[ok]
        if np.isnan(a_s).all():
            return None  # zee of buiten Nederland
        m = 256 + 2 * P
        blk = lambda a: a.reshape(m, F3, m, F3)
        with np.errstate(all='ignore'):
            top = np.nanmax(blk(a_s), axis=(1, 3))                        # hoogste punt per cel
            ground = np.nanmin(blk(a_t), axis=(1, 3))                     # laagste gemeten grond per cel
            gat = np.mean(blk(np.isnan(a_t) & ~np.isnan(a_s)), axis=(1, 3))  # deel zonder maaiveld maar met oppervlak: gebouw
        okg = ~np.isnan(ground)
        if okg.any() and not okg.all():
            ground = fillnodata(np.where(okg, ground, LEEG).astype(np.float32), mask=okg.astype(np.uint8), max_search_distance=40)
            ground[ground < LEEG + 1] = np.nan
        hgt = np.nan_to_num(top - ground, nan=0.0)
        hgt = np.clip(np.round(hgt), 0, 255).astype(np.uint8)[P:-P, P:-P]
        hgt[hgt < 2] = 0  # ruis en lage begroeiing
        kind = np.where((gat[P:-P, P:-P] > 0.3) & (hgt > 0), 1, 0).astype(np.uint8)  # 1 = gebouw, 0 = bomen
        for cx, cy, code, h in by_tile.get((x, y), []):
            if h >= hgt[cy, cx]:
                hgt[cy, cx], kind[cy, cx] = h, code
        return encode(np.dstack([hgt, kind, np.zeros_like(hgt)]), 'png') if hgt.max() > 0 else None
    with open(path + '.deel', 'wb') as fh, cf.ThreadPoolExecutor(THREADS) as ex:
        wr = Writer(fh)
        for i, ((x, y), data) in enumerate(zip(jobs, ex.map(work, jobs))):
            if data:
                wr.write_tile(zxy_to_tileid(OZ, x, y), data)
                n += 1
            if i % 20 == 0 or i == len(jobs) - 1:
                progress('obstakels (AHN)', i + 1, len(jobs), t0)
        meta = {'name': f'{naam} obstakels', 'attribution': 'Hoogte: AHN (CC0) via PDOK; masten: © OpenStreetMap-bijdragers (ODbL)',
                'uzk': {'rol': 'obstakels', 'pakket': naam, 'versie': VERSIE, 'tilesize': 256, 'gebouwen': True,
                        'soorten': 'groen: 0 bomen, 1 gebouw, 2-10 masten en torens zoals de app',
                        'bron': ['AHN DSM en DTM (2 m)', 'OpenStreetMap (masten)'], 'datum': date.today().isoformat()}}
        wr.finalize(header(TileType.PNG, bbox, OZ, OZ), meta)
    os.replace(path + '.deel', path)
    print(f'\n  {path}: {n} tegels met obstakels (van {len(jobs)}), {os.path.getsize(path) / 1e6:.1f} MB')


# ---------- uitknippen uit een groot PMTiles-bestand op internet ----------
PROTOMAPS = 'https://build.protomaps.com/{datum}.pmtiles'
MAPTERHORN = 'https://download.mapterhorn.com/'


def get_range(url, off, n, tries=6):
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers={'Range': f'bytes={off}-{off + n - 1}', 'User-Agent': 'dronebereik-pakket'})
            with urllib.request.urlopen(req, timeout=120) as r:
                b = r.read()
            if len(b) == n:
                return b
            err = f'{len(b)} van {n} bytes'
        except Exception as e:
            err = e
        time.sleep(2 * (t + 1))
    raise RuntimeError(f'ophalen mislukt: {url} ({err})')


def extract(url, path, bbox, minz, maxz, uzk, label):
    """Knipt bbox (zoom minz-maxz) uit een PMTiles-bestand op internet, met zo min mogelijk verzoeken:
    eerst de benodigde mappen, dan de tegeldata in grote aaneengesloten stukken, 8 tegelijk."""
    h = deserialize_header(get_range(url, 0, 127))
    meta = json.loads(gzip.decompress(get_range(url, h['metadata_offset'], h['metadata_length'])) if h['metadata_length'] else b'{}')
    maxz = min(maxz, h['max_zoom'])
    want = []
    for z in range(max(minz, h['min_zoom']), maxz + 1):
        x0, y0, x1, y1 = tile_range(bbox, z)
        want += [zxy_to_tileid(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    want.sort()
    print(f'  {label}: {len(want)} tegels opzoeken (zoom {minz}-{maxz})')
    root = deserialize_directory(get_range(url, h['root_offset'], h['root_length']))
    dirs, found = {}, []

    def load_leaf(e):
        return deserialize_directory(get_range(url, h['leaf_directory_offset'] + e.offset, e.length))
    level = [(root, want)]
    while level:  # per niveau: alle benodigde bladmappen tegelijk ophalen
        nxt = {}
        for entries, ids in level:
            for tid in ids:
                e = find_tile(entries, tid)
                if e is None:
                    continue
                if e.run_length == 0:
                    nxt.setdefault((e.offset, e.length), (e, []))[1].append(tid)
                else:
                    found.append((tid, e.offset, e.length))
        with cf.ThreadPoolExecutor(THREADS) as ex:
            leaves = list(ex.map(lambda k: load_leaf(nxt[k][0]), list(nxt)))
        level = [(lv, nxt[k][1]) for lv, k in zip(leaves, list(nxt))]
    found.sort()
    total = sum(n for o, n in {(o, n) for _, o, n in found})
    print(f'  {label}: {len(found)} tegels, {total / 1e6:.0f} MB te downloaden')
    # aaneengesloten stukken van hooguit 16 MB; kleine gaten worden meegenomen
    spans = sorted({(o, n) for _, o, n in found})
    chunks, cur = [], None
    for o, n in spans:
        if cur and o - cur[1] < 1 << 18 and o + n - cur[0] < 16 << 20:
            cur[1] = max(cur[1], o + n)
        else:
            cur = [o, o + n]
            chunks.append(cur)
    starts = [c[0] for c in chunks]
    import bisect
    refs = [0] * len(chunks)
    for _, o, _ in found:
        refs[bisect.bisect_right(starts, o) - 1] += 1
    data_off = h['tile_data_offset']
    t0, done = time.time(), 0
    with open(path + '.deel', 'wb') as fh, cf.ThreadPoolExecutor(THREADS) as ex:
        wr = Writer(fh)
        fut, have = {}, {}
        nexti = 0

        def ensure(ci):
            nonlocal nexti
            while nexti < len(chunks) and nexti <= ci + 2 * THREADS:  # vooruit ophalen
                a, b = chunks[nexti]
                fut[nexti] = ex.submit(get_range, url, data_off + a, b - a)
                nexti += 1
            if ci not in have:
                have[ci] = fut.pop(ci).result()
            return have[ci]
        for tid, o, n in found:
            ci = bisect.bisect_right(starts, o) - 1
            buf = ensure(ci)
            wr.write_tile(tid, buf[o - chunks[ci][0]:o - chunks[ci][0] + n])
            refs[ci] -= 1
            if refs[ci] == 0:
                del have[ci]
            done += 1
            if done % 500 == 0 or done == len(found):
                progress(label, done, len(found), t0)
        meta['uzk'] = uzk
        hd = header(h['tile_type'], bbox, max(minz, h['min_zoom']), maxz)
        hd['tile_compression'] = h['tile_compression']
        wr.finalize(hd, meta)
    os.replace(path + '.deel', path)
    print(f'\n  {path}: {os.path.getsize(path) / 1e6:.1f} MB')


def protomaps_url():
    """De nieuwste dagelijkse wereldkaart van Protomaps."""
    for d in range(0, 10):
        datum = date.fromordinal(date.today().toordinal() - d).strftime('%Y%m%d')
        url = PROTOMAPS.format(datum=datum)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method='HEAD', headers={'User-Agent': 'dronebereik-pakket'}), timeout=30) as r:
                if int(r.headers.get('Content-Length', 0)) > 1e9:
                    return url, datum
        except Exception:
            pass
    raise RuntimeError('geen recente Protomaps-kaart gevonden op build.protomaps.com')


def build_map(naam, bbox, maxz, out):
    url, datum = protomaps_url()
    print(f'  Protomaps-kaart van {datum}')
    extract(url, os.path.join(out, f'{naam}-kaart.pmtiles'), bbox, 0, maxz,
            {'rol': 'kaart', 'pakket': naam, 'versie': VERSIE, 'bron': [f'Protomaps basemap {datum} (OpenStreetMap, ODbL)'], 'datum': date.today().isoformat()}, 'kaart')


def build_terrain_mapterhorn(naam, bbox, maxz, out):
    """Mapterhorn: dezelfde hoogtetegels als de app online gebruikt (Copernicus plus nationale lidar).
    planet.pmtiles heeft zoom 0-12; fijnere zooms staan per gebied in losse bestanden (z6-x-y.pmtiles)."""
    uzk = {'rol': 'terrein', 'pakket': naam, 'versie': VERSIE, 'encoding': 'terrarium', 'tilesize': 512,
           'bron': ['Mapterhorn (Copernicus GLO-30 en nationale lidar)'], 'datum': date.today().isoformat()}
    path = os.path.join(out, f'{naam}-terrein.pmtiles')
    if maxz <= 12:
        return extract(MAPTERHORN + 'planet.pmtiles', path, bbox, 6, maxz, uzk, 'terrein (Mapterhorn)')
    # zoom 13+: per blok op zoom 6 een eigen bestand; samenvoegen tot één pakketbestand
    parts = [(MAPTERHORN + 'planet.pmtiles', 6, 12)]
    x0, y0, x1, y1 = tile_range(bbox, 6)
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            parts.append((MAPTERHORN + f'6-{x}-{y}.pmtiles', 13, maxz))
    tmp = []
    for i, (u, a, b) in enumerate(parts):
        pth = path + f'.{i}'
        try:
            extract(u, pth, bbox, a, b, uzk, f'terrein (Mapterhorn {os.path.basename(u)})')
            tmp.append(pth)
        except RuntimeError as e:
            print(f'  {os.path.basename(u)} overgeslagen: {e}')  # geen fijne data hier
    merge(tmp, path, bbox, uzk)
    for t in tmp:
        os.remove(t)


def merge(paths, path, bbox, uzk):
    from pmtiles.reader import MmapSource, Reader, all_tiles
    tiles, hd, meta = {}, None, {}
    files = [open(p, 'rb') for p in paths]
    try:
        for f in files:
            r = Reader(MmapSource(f))
            h = r.header()
            hd = hd or h
            meta = meta or r.metadata()
            for (z, x, y), data in all_tiles(r.get_bytes):
                tiles[zxy_to_tileid(z, x, y)] = data
        with open(path + '.deel', 'wb') as fh:
            wr = Writer(fh)
            for tid in sorted(tiles):
                wr.write_tile(tid, tiles[tid])
            meta['uzk'] = uzk
            from pmtiles.tile import tileid_to_zxy
            zs = [tileid_to_zxy(t)[0] for t in (min(tiles), max(tiles))]
            out = header(hd['tile_type'], bbox, zs[0], zs[1])
            out['tile_compression'] = hd['tile_compression']
            wr.finalize(out, meta)
    finally:
        for f in files:
            f.close()
    os.replace(path + '.deel', path)
    print(f'  {path}: {len(tiles)} tegels, {os.path.getsize(path) / 1e6:.1f} MB')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('naam')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--bbox', help='west,zuid,oost,noord in graden')
    g.add_argument('--punt', help='lat,lon van het midden (met --straal)')
    g.add_argument('--land', choices=sorted(LANDEN), help='een heel land')
    ap.add_argument('--straal', type=float, default=10, help='km rond --punt (standaard 10)')
    ap.add_argument('--terrein', default='mapterhorn', help='mapterhorn (standaard), copernicus, ahn, een map met GeoTIFFs, of combinaties met komma (latere gaat voor); "geen" slaat over')
    ap.add_argument('--terrein-zoom', type=int, help='hoogste zoom (512 px-tegels): 11 ≈ 24 m, 12 ≈ 12 m, 13 ≈ 6 m, 14 ≈ 3 m in NL; standaard passend bij de bron')
    ap.add_argument('--precisie', type=float, default=0.25, help='hoogtes afronden op zoveel meter (standaard 0,25)')
    ap.add_argument('--terrein-min', type=int, default=6, help='laagste zoom (standaard 6)')
    ap.add_argument('--formaat', choices=['webp', 'png'], default='webp')
    ap.add_argument('--obstakels', default='meta', choices=['meta', 'ahn', 'geen'])
    ap.add_argument('--kaart', type=int, default=14, help='ondergrondkaart (Protomaps) tot deze zoom; 0 = geen kaart (standaard 14)')
    ap.add_argument('--geen-masten', action='store_true', help='bij ahn: geen masten uit OpenStreetMap toevoegen')
    ap.add_argument('--draden', type=int, default=8, help='tegels tegelijk (standaard 8; meer helpt bij een snelle verbinding)')
    ap.add_argument('--uit', default=os.path.join(HERE, '..', 'pakketten'))
    a = ap.parse_args()
    global THREADS
    THREADS = max(1, a.draden)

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
    # AHN wordt met range-verzoeken gelezen: zo haalt GDAL alleen de nodige stukken op
    os.environ.setdefault('GDAL_DISABLE_READDIR_ON_OPEN', 'EMPTY_DIR')
    os.environ.setdefault('CPL_VSIL_CURL_ALLOWED_EXTENSIONS', '.tif')
    os.environ.setdefault('GDAL_HTTP_MULTIRANGE', 'YES')
    os.environ.setdefault('GDAL_HTTP_MERGE_CONSECUTIVE_RANGES', 'YES')
    os.environ.setdefault('VSI_CACHE', 'TRUE')
    os.environ.setdefault('CPL_VSIL_CURL_CACHE_SIZE', str(1 << 30))  # gedeeld tussen draden: buurtegels lezen dezelfde blokken
    os.environ.setdefault('VSI_CACHE_SIZE', str(256 << 20))
    os.environ.setdefault('GDAL_CACHEMAX', '512')
    os.environ.setdefault('GDAL_HTTP_MAX_RETRY', '4')
    os.environ.setdefault('GDAL_HTTP_RETRY_DELAY', '3')
    print(f'Pakket "{a.naam}", gebied {bbox}')
    if a.terrein == 'mapterhorn':
        build_terrain_mapterhorn(a.naam, bbox, a.terrein_zoom or 12, a.uit)
    elif a.terrein != 'geen':
        srcs = []
        for t in a.terrein.split(','):
            if t == 'ahn':  # AHN alleen boven op Copernicus: daarbuiten (zee, buurlanden) blijft er hoogte
                if not any(isinstance(x, Copernicus) for x in srcs):
                    srcs.append(Copernicus())
                srcs.append(AHN('dtm', 2, vul=True))
                if a.terrein_zoom is None:
                    a.terrein_zoom = 13  # ~6 m: fijner kan (--terrein-zoom 14), maar wordt 4x zo groot
            else:
                srcs.append(Copernicus() if t == 'copernicus' else GeoTiffMap(t))
        build_terrain(a.naam, bbox, srcs, a.terrein_min, a.terrein_zoom, a.formaat, a.precisie, a.uit)
    if a.obstakels == 'meta':
        build_obstacles_meta(a.naam, bbox, a.uit)
    elif a.obstakels == 'ahn':
        build_obstacles_ahn(a.naam, bbox, a.uit, not a.geen_masten)
    if a.kaart:
        build_map(a.naam, bbox, a.kaart, a.uit)
    print('Klaar. Zet de .pmtiles-bestanden in de app via Offline pakketten → Bestand kiezen.')


if __name__ == '__main__':
    main()
