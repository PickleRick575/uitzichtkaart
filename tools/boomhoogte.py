"""Boomhoogtes voor een gebied ophalen en als kaarttegels in de app zetten.

Bron: Meta & WRI, High Resolution Canopy Height Maps (CHM v1, ~1 m, CC BY 4.0),
https://registry.opendata.aws/dataforgood-fb-forests/

De bestanden staan op AWS als BigTIFF per quadkey (zoom 9, Web Mercator, 65536 x 65536 px,
1 rij per strip, deflate + predictor). Hun server staat geen browsertoegang toe (geen CORS),
daarom haalt dit script vooraf de rijen op die het gebied nodig heeft.

Uitvoer: boom/14/{x}/{y}.png (grijswaarde = boomhoogte in meters, 0 = geen boom; elke pixel is
het maximum van 8 x 8 bronpixels, ongeveer 6-7 m in Europa) en boom/gebieden.json.

Gebruik:  python tools/boomhoogte.py <naam> <lat>,<lon> [straal_km]
          python tools/boomhoogte.py lauterbrunnen 46.59,7.91 10
"""
import json
import math
import os
import struct
import sys
import time
import urllib.request
import zlib
from datetime import date

import numpy as np

SRC = 'https://dataforgood-fb-data.s3.amazonaws.com/forests/v1/alsgedi_global_v6_float/chm/{q}.tif'
QZ, SZ, OZ = 9, 17, 14          # zoom van de bronbestanden, pixelzoom van de bron, pixelzoom van de uitvoer
F = 2 ** (SZ - OZ)              # 8 bronpixels per uitvoerpixel
FILE_PX = 2 ** (SZ - QZ) * 256  # 65536
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'boom')


def world_px(lat, lon, z):
    s = math.sin(math.radians(lat))
    n = 256 * 2 ** z
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def quadkey(x, y, z):
    return ''.join(str(((x >> i) & 1) + 2 * ((y >> i) & 1)) for i in range(z - 1, -1, -1))


def get(url, a=None, b=None, tries=4):
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers={'Range': f'bytes={a}-{b}'} if a is not None else {})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            err = e
        except Exception as e:  # netwerkfout: even wachten en opnieuw
            err = e
        time.sleep(2 * (t + 1))
    raise RuntimeError(f'ophalen mislukt: {url} ({err})')


def strips(url):
    """Geeft (offsets, bytecounts) van alle strips, of None als het bestand niet bestaat."""
    head = get(url, 0, 65535)
    if head is None:
        return None
    if head[:4] != b'II+\x00':
        raise RuntimeError('onverwacht bestandsformaat (geen little-endian BigTIFF)')
    off = struct.unpack('<Q', head[8:16])[0]
    n = struct.unpack('<Q', head[off:off + 8])[0]
    tags = {}
    for i in range(n):
        e = head[off + 8 + i * 20: off + 28 + i * 20]
        tag, typ, cnt = struct.unpack('<HHQ', e[:12])
        tags[tag] = (typ, cnt, e[12:20])
    w = struct.unpack('<Q', tags[256][2])[0] if tags[256][0] == 16 else struct.unpack('<I', tags[256][2][:4])[0]
    comp = struct.unpack('<H', tags[259][2][:2])[0]
    pred = struct.unpack('<H', tags[317][2][:2])[0] if 317 in tags else 1
    bps = struct.unpack('<H', tags[258][2][:2])[0]
    rps = struct.unpack('<H' if tags[278][0] == 3 else '<I', tags[278][2][:2 if tags[278][0] == 3 else 4])[0]
    if (w, comp, bps, rps) != (FILE_PX, 8, 8, 1):
        raise RuntimeError(f'onverwachte indeling: breedte {w}, compressie {comp}, bits {bps}, rijen per strip {rps}')

    def arr(tag):
        typ, cnt, raw = tags[tag]
        size, dt = {16: (8, '<u8'), 4: (4, '<u4'), 3: (2, '<u2')}[typ]
        pos = struct.unpack('<Q', raw)[0]
        return np.frombuffer(get(url, pos, pos + cnt * size - 1), dtype=dt)
    return arr(273).astype(np.int64), arr(279).astype(np.int64), pred


def rows(url, offs, cnts, pred, r0, r1, c0, c1):
    """Leest rijen r0..r1-1, kolommen c0..c1-1 (uint8)."""
    out = np.empty((r1 - r0, c1 - c0), np.uint8)
    step = 256
    for a in range(r0, r1, step):
        b = min(a + step, r1)
        start, end = offs[a], offs[b - 1] + cnts[b - 1] - 1
        blob = get(url, int(start), int(end))
        for r in range(a, b):
            p = int(offs[r] - start)
            line = np.frombuffer(zlib.decompress(blob[p:p + int(cnts[r])]), np.uint8)
            if pred == 2:
                line = np.cumsum(line, dtype=np.uint8)  # horizontale predictor, modulo 256
            out[r - r0] = line[c0:c1]
    return out


def png_gray(a):
    h, w = a.shape
    raw = b''.join(b'\x00' + a[i].tobytes() for i in range(h))
    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    naam = sys.argv[1]
    lat, lon = (float(v) for v in sys.argv[2].replace(' ', '').split(','))
    km = float(sys.argv[3]) if len(sys.argv) > 3 else 10
    if not (1 <= km <= 40):
        sys.exit('Kies een straal tussen 1 en 40 km.')
    dlat, dlon = km / 110.574, km / (111.320 * math.cos(math.radians(lat)))
    s, n, w, e = lat - dlat, lat + dlat, lon - dlon, lon + dlon
    x0, y0 = world_px(n, w, OZ)
    x1, y1 = world_px(s, e, OZ)
    tx0, ty0, tx1, ty1 = int(x0 // 256), int(y0 // 256), int(x1 // 256), int(y1 // 256)
    per = 2 ** (OZ - QZ)  # uitvoertegels per bronbestand, per richting (32)
    files = {}
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            files.setdefault((tx // per, ty // per), []).append((tx, ty))
    ntiles = sum(len(v) for v in files.values())
    print(f'{naam}: {ntiles} tegels uit {len(files)} bronbestand(en), straal {km:g} km')
    done = 0
    t0 = time.time()
    for (fx, fy), tiles in files.items():
        q = quadkey(fx, fy, QZ)
        url = SRC.format(q=q)
        info = strips(url)
        if info is None:
            print(f'  bronbestand {q} bestaat niet (zee of geen data), overgeslagen')
            continue
        offs, cnts, pred = info
        ux0 = min(t[0] for t in tiles) - fx * per
        ux1 = max(t[0] for t in tiles) - fx * per + 1
        uy0 = min(t[1] for t in tiles) - fy * per
        uy1 = max(t[1] for t in tiles) - fy * per + 1
        c0, c1 = ux0 * 256 * F, ux1 * 256 * F
        for uy in range(uy0, uy1):  # per rij uitvoertegels: 2048 bronrijen
            r0 = uy * 256 * F
            blk = rows(url, offs, cnts, pred, r0, r0 + 256 * F, c0, c1)
            pooled = blk.reshape(256, F, -1, F).max(axis=(1, 3))
            for ux in range(ux0, ux1):
                tx, ty = fx * per + ux, fy * per + uy
                if (tx, ty) not in tiles:
                    continue
                d = os.path.join(ROOT, str(OZ), str(tx))
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, f'{ty}.png'), 'wb') as fh:
                    fh.write(png_gray(np.ascontiguousarray(pooled[:, (ux - ux0) * 256:(ux - ux0 + 1) * 256])))
                done += 1
            el = time.time() - t0
            print(f'  {done}/{ntiles} tegels  ({el:.0f} s, nog ~{el / max(done, 1) * (ntiles - done):.0f} s)', flush=True)
    idx = os.path.join(ROOT, 'gebieden.json')
    try:
        with open(idx, encoding='utf-8') as fh:
            gebieden = json.load(fh)
    except FileNotFoundError:
        gebieden = []
    gebieden = [g for g in gebieden if g['naam'] != naam]
    gebieden.append({'naam': naam, 'bbox': [round(w, 5), round(s, 5), round(e, 5), round(n, 5)], 'z': OZ,
                     'bron': 'Meta & WRI High Resolution Canopy Height v1 (CC BY 4.0)', 'datum': date.today().isoformat()})
    with open(idx, 'w', encoding='utf-8') as fh:
        json.dump(gebieden, fh, ensure_ascii=False, indent=1)
    print(f'Klaar: {done} tegels in boom/{OZ}/, gebied "{naam}" staat in boom/gebieden.json')


if __name__ == '__main__':
    main()
