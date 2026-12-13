#!/usr/bin/env python3
"""
pota_rove_video.py - turn Parks on the Air ADIF logs into a short animated map video.

    python pota_rove_video.py park1.adi park2.adi ... -o rove.mp4

What it does
  * Reads any number of ADIF files (POTACAT, World Radio League, HAMRS, etc.), groups the
    contacts by the park you activated (MY_POTA_REF / MY_SIG_INFO) and plays them back in
    time order: a little car drives between your parks on a local inset map while every
    contact arcs out across the big map.
  * Park names and coordinates come from the POTA API (cached). Contact positions come from
    LAT/LON, else GRIDSQUARE, else the centre of the US state. Contacts with none of those
    are counted but not drawn.

Requirements
    pip install numpy pycairo        (or cairocffi instead of pycairo)
    ffmpeg on your PATH              (or: pip install imageio-ffmpeg)
  The first run downloads map outlines (about 2 MB) into ~/.cache/pota_rove.

Options
    -o FILE          output video (default rove.mp4)
    --config FILE    JSON with optional tweaks, all keys optional:
                       "title", "tagline", "place", "units" ("mi" or "km")
                       "parks":    {"US-1595": {"name": "Sandy Point", "lat": 39.02, "lon": -76.41}}
                       "contacts": {"K5SNS": [34.83, -92.22]}            exact spot for a callsign
                       "legs":     [[[lon, lat], ...], ...]              drive path between stops
                       "inset_geojson": "file or URL"                    finer shoreline for the inset
                       "inset_labels":  [["Chesapeake Bay", -76.37, 39.045]]
    --track FILE     GPX or GeoJSON track of the real drive (split at the parks automatically)
    --roads          ask the public OSRM server for driving routes between the parks
    --km             distances in kilometres
    --no-sound       no ping per contact
    --stills T ...   write PNG frames at these times (seconds) instead of the video
"""
import argparse, calendar, io, json, math, os, re, shutil, subprocess, sys, tarfile, time, urllib.request, wave
import numpy as np
try:
    import cairo
except ImportError:
    import cairocffi as cairo

W, H, FPS = 1280, 720, 30
PX = 400                                   # width of the left panel
IX, IY, IW, IH = 16, 92, 368, 276          # inset map rectangle
CACHE = os.path.join(os.path.expanduser('~'), '.cache', 'pota_rove')
US_ATLAS = 'https://registry.npmjs.org/us-atlas/-/us-atlas-3.0.1.tgz'
WORLD_ATLAS = 'https://registry.npmjs.org/world-atlas/-/world-atlas-2.0.2.tgz'
INK, GREEN = (0.17, 0.2, 0.28), (0.2, 0.6, 0.36)
BANDS = ['160m', '80m', '60m', '40m', '30m', '20m', '17m', '15m', '12m', '10m', '6m', '2m']
BAND_COL = {'160m': (.45, .3, .25), '80m': (.6, .3, .7), '60m': (.3, .6, .7), '40m': (.33, .36, .84), '30m': (.15, .65, .6),
            '20m': (.96, .42, .26), '17m': (.9, .65, .1), '15m': (.85, .25, .5), '12m': (.5, .7, .2), '10m': (.2, .55, .9),
            '6m': (.7, .2, .2), '2m': (.4, .4, .45)}
BAND_HZ = dict(zip(BANDS, [440, 523.3, 587.3, 659.3, 784, 880, 987.8, 1046.5, 1174.7, 1318.5, 1568, 1760]))
STATE_LL = {'AL': (32.8, -86.8), 'AK': (64.0, -152.0), 'AZ': (34.2, -111.7), 'AR': (34.9, -92.4), 'CA': (37.2, -119.4),
            'CO': (39.0, -105.5), 'CT': (41.6, -72.7), 'DE': (39.0, -75.5), 'DC': (38.9, -77.0), 'FL': (28.6, -82.4),
            'GA': (32.7, -83.4), 'HI': (20.3, -156.4), 'ID': (44.4, -114.6), 'IL': (40.0, -89.2), 'IN': (39.9, -86.3),
            'IA': (42.1, -93.5), 'KS': (38.5, -98.4), 'KY': (37.5, -85.3), 'LA': (31.1, -92.0), 'ME': (45.4, -69.2),
            'MD': (39.0, -76.8), 'MA': (42.3, -71.8), 'MI': (44.3, -85.4), 'MN': (46.3, -94.3), 'MS': (32.7, -89.7),
            'MO': (38.4, -92.5), 'MT': (47.0, -109.6), 'NE': (41.5, -99.8), 'NV': (39.3, -116.6), 'NH': (43.7, -71.6),
            'NJ': (40.2, -74.7), 'NM': (34.4, -106.1), 'NY': (42.9, -75.5), 'NC': (35.6, -79.4), 'ND': (47.4, -100.5),
            'OH': (40.3, -82.8), 'OK': (35.6, -97.5), 'OR': (43.9, -120.6), 'PA': (40.9, -77.8), 'RI': (41.7, -71.5),
            'SC': (33.9, -80.9), 'SD': (44.4, -100.2), 'TN': (35.9, -86.4), 'TX': (31.5, -99.3), 'UT': (39.3, -111.7),
            'VT': (44.1, -72.7), 'VA': (37.5, -78.8), 'WA': (47.4, -120.5), 'WV': (38.6, -80.6), 'WI': (44.6, -89.9),
            'WY': (43.0, -107.5), 'PR': (18.2, -66.4)}
NUMWORD = ['Zero', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten']


# ------------------------------------------------------------------ fetching and caching
def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'pota-rove-video/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def cached(name, getter):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name)
    if not os.path.exists(path):
        data = getter()
        with open(path, 'wb') as f: f.write(data)
    with open(path, 'rb') as f:
        return f.read()

def from_tgz(url, member):
    def get():
        print('downloading', url)
        with tarfile.open(fileobj=io.BytesIO(fetch(url, 60)), mode='r:gz') as t:
            return t.extractfile(member).read()
    return json.loads(cached(member.replace('/', '_'), get))

def park_lookup(ref):
    """Name and position of a park from the POTA API, or None if offline/unknown."""
    try:
        d = json.loads(cached('park_%s.json' % re.sub(r'\W', '_', ref), lambda: fetch('https://api.pota.app/park/' + ref, 8)))
        return dict(name=d['name'], lat=float(d['latitude']), lon=float(d['longitude']))
    except Exception:
        return None


# ------------------------------------------------------------------ geometry helpers
def topo_features(topo, obj):
    """Decode a TopoJSON object into [{'props':..., 'polys': [[ring, ...], ...]}]."""
    sc, tr = topo['transform']['scale'], topo['transform']['translate']
    arcs = []
    for a in topo['arcs']:
        x = y = 0; pts = []
        for dx, dy in a:
            x += dx; y += dy; pts.append((x * sc[0] + tr[0], y * sc[1] + tr[1]))
        arcs.append(pts)
    def ring(idx):
        out = []
        for i in idx:
            a = arcs[i] if i >= 0 else arcs[~i][::-1]
            out += a[1:] if out else a
        return out
    def polys(g):
        if g['type'] == 'Polygon': return [[ring(r) for r in g['arcs']]]
        if g['type'] == 'MultiPolygon': return [[ring(r) for r in p] for p in g['arcs']]
        return []
    return [dict(props=g.get('properties') or {}, polys=polys(g)) for g in topo['objects'][obj]['geometries']]

def geojson_features(gj):
    out = []
    for f in gj.get('features', [gj]):
        g = f.get('geometry') or f
        if g.get('type') == 'Polygon': out.append(dict(props=f.get('properties') or {}, polys=[g['coordinates']]))
        elif g.get('type') == 'MultiPolygon': out.append(dict(props=f.get('properties') or {}, polys=g['coordinates']))
    return out

def hav_miles(a, b, c, d):
    a, b, c, d = map(math.radians, (a, b, c, d))
    h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))

def grid_ll(g):
    g = g.strip().upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6:
        return lat + (ord(g[5]) - 65) * 2.5 / 60 + 1.25 / 60, lon + (ord(g[4]) - 65) * 5 / 60 + 2.5 / 60
    return lat + .5, lon + 1

def adif_ll(s):
    m = re.match(r'([NSEW])(\d+) ([\d.]+)', s.strip())
    v = int(m.group(2)) + float(m.group(3)) / 60
    return -v if m.group(1) in 'SW' else v


# ------------------------------------------------------------------ logs
def parse_adif(path):
    txt = open(path, encoding='utf-8', errors='replace').read()
    m = re.search(r'<EOH>', txt, re.I)
    if m: txt = txt[m.end():]
    out = []
    for rec in re.split(r'<EOR>', txt, flags=re.I):
        d = {}
        for m in re.finditer(r'<(\w+):(\d+)(?::\w)?>', rec):
            d[m.group(1).upper()] = rec[m.end():m.end() + int(m.group(2))].strip()
        if d.get('CALL'): out.append(d)
    return out

def load(files, cfg):
    parks, seen = {}, set()
    for path in files:
        for d in parse_adif(path):
            key = (d['CALL'], d.get('QSO_DATE'), d.get('TIME_ON'), d.get('BAND'))
            if key in seen: continue            # same contact logged twice (e.g. POTA + WWFF)
            seen.add(key)
            ref = (d.get('MY_POTA_REF') or d.get('MY_SIG_INFO') or os.path.splitext(os.path.basename(path))[0]).split(',')[0].strip()
            p = parks.setdefault(ref, dict(ref=ref, q=[], my=d))
            pos = None
            try:
                if d['CALL'] in cfg.get('contacts', {}): pos = tuple(cfg['contacts'][d['CALL']])
                elif d.get('LAT') and d.get('LON'): pos = (adif_ll(d['LAT']), adif_ll(d['LON']))
                elif len(d.get('GRIDSQUARE', '')) >= 4: pos = grid_ll(d['GRIDSQUARE'])
                elif d.get('STATE', '').upper() in STATE_LL: pos = STATE_LL[d['STATE'].upper()]
            except Exception:
                pos = None
            tt = (d.get('TIME_ON', '0000') + '00')[:6]; dt = d.get('QSO_DATE', '19700101')
            sec = calendar.timegm((int(dt[:4]), int(dt[4:6]), int(dt[6:8]), int(tt[:2]), int(tt[2:4]), int(tt[4:6])))
            us = d.get('DXCC') in ('291', '110', '6') or 'united states' in d.get('COUNTRY', '').lower()
            p['q'].append(dict(call=d['CALL'], pos=pos, band=d.get('BAND', '?').lower(), sec=sec, us=us,
                               state=d.get('STATE', '').upper(), country=d.get('COUNTRY', '') or d.get('DXCC', ''),
                               p2p=bool(d.get('POTA_REF') or d.get('SIG', '').upper() == 'POTA')))
    out = []
    for ref, p in parks.items():
        p['q'].sort(key=lambda r: r['sec'])
        info = dict(cfg.get('parks', {}).get(ref, {}))
        if not {'name', 'lat', 'lon'} <= set(info):
            info = {**(park_lookup(ref) or {}), **info}
        my = p.pop('my')
        if 'lat' not in info:
            try:
                if my.get('MY_LAT'): info['lat'], info['lon'] = adif_ll(my['MY_LAT']), adif_ll(my['MY_LON'])
                else: info['lat'], info['lon'] = grid_ll(my['MY_GRIDSQUARE'])
            except Exception:
                sys.exit('No position for %s: add it under "parks" in a --config file.' % ref)
        p.update(name=info.get('name', ref), lat=info['lat'], lon=info['lon'], call=my.get('STATION_CALLSIGN') or my.get('OPERATOR') or '')
        for r in p['q']:
            r['mi'] = hav_miles(p['lat'], p['lon'], *r['pos']) if r['pos'] else 0
        out.append(p)
    out.sort(key=lambda p: p['q'][0]['sec'])
    return out


# ------------------------------------------------------------------ the drive
def read_track(path):
    txt = open(path, encoding='utf-8', errors='replace').read()
    if path.lower().endswith('.gpx'):
        return [(float(m.group(2)), float(m.group(1))) for m in re.finditer(r'<(?:trkpt|rtept)[^>]*?lat="([-\d.]+)"[^>]*?lon="([-\d.]+)"', txt)] or \
               [(float(m.group(1)), float(m.group(2))) for m in re.finditer(r'<(?:trkpt|rtept)[^>]*?lon="([-\d.]+)"[^>]*?lat="([-\d.]+)"', txt)]
    pts = []
    def walk(o):
        if isinstance(o, dict):
            if o.get('type') == 'LineString': pts.extend((c[0], c[1]) for c in o['coordinates'])
            elif o.get('type') == 'MultiLineString': [pts.extend((c[0], c[1]) for c in l) for l in o['coordinates']]
            else: [walk(v) for v in o.values()]
        elif isinstance(o, list): [walk(v) for v in o]
    walk(json.loads(txt))
    return pts

def make_legs(parks, cfg, args):
    n = len(parks) - 1
    ends = [((a['lon'], a['lat']), (b['lon'], b['lat'])) for a, b in zip(parks, parks[1:])]
    if len(cfg.get('legs', [])) == n:
        return [[tuple(p) for p in leg] for leg in cfg['legs']]
    if args.track:
        pts = read_track(args.track); idx = []; start = 0
        for p in parks:
            k = min(range(start, len(pts)), key=lambda i: (pts[i][0] - p['lon']) ** 2 * .6 + (pts[i][1] - p['lat']) ** 2)
            idx.append(k); start = k
        return [[a] + pts[i:j + 1] + [b] for (a, b), i, j in zip(ends, idx, idx[1:])]
    if args.roads:
        legs = []
        for a, b in ends:
            try:
                url = 'https://router.project-osrm.org/route/v1/driving/%f,%f;%f,%f?overview=full&geometries=geojson' % (a + b)
                co = json.loads(fetch(url, 15))['routes'][0]['geometry']['coordinates']
                legs.append([a] + [(c[0], c[1]) for c in co] + [b])
            except Exception as e:
                print('road lookup failed (%s); using a straight line' % e); legs.append([a, b])
            time.sleep(1)
        return legs
    return [[a, b] for a, b in ends]


# ------------------------------------------------------------------ drawing helpers
def rr(c, x, y, w, h, r):
    c.new_sub_path(); c.arc(x + w - r, y + r, r, -math.pi / 2, 0); c.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    c.arc(x + r, y + h - r, r, math.pi / 2, math.pi); c.arc(x + r, y + r, r, math.pi, 1.5 * math.pi); c.close_path()

FONT = 'Poppins'
def text(c, s, x, y, size, col=INK, bold=False, a=1.0, align='l'):
    c.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    c.set_font_size(size)
    w = c.text_extents(s)[4]
    if align == 'c': x -= w / 2
    if align == 'r': x -= w
    c.set_source_rgba(col[0], col[1], col[2], a); c.move_to(x, y); c.show_text(s); c.new_path()
    return w

def poly_path(c, feats, proj, rect):
    """Add polygons to the path, skipping those that fall outside rect or can't be projected."""
    x0, y0, x1, y1 = rect
    for f in feats:
        for poly in f['polys']:
            rings = []
            for ring in poly:
                pts = [proj(q[0], q[1]) for q in ring]
                if any(p is None for p in pts): rings = []; break
                rings.append(pts)
            if not rings: continue
            xs = [p[0] for p in rings[0]]; ys = [p[1] for p in rings[0]]
            if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1: continue
            for pts in rings:
                c.move_to(*pts[0])
                for p in pts[1:]: c.line_to(*p)
                c.close_path()

def ease(u): return 0 if u <= 0 else 1 if u >= 1 else u * u * (3 - 2 * u)
def back(u):
    if u <= 0: return 0
    if u >= 1: return 1
    s = 1.70158; u -= 1
    return u * u * ((s + 1) * u + s) + 1

def tree(c, x, y, s, a=1.0):
    c.set_source_rgba(0.45, 0.3, 0.2, a); c.rectangle(x - s * .12, y + s * .2, s * .24, s * .45); c.fill()
    c.set_source_rgba(GREEN[0], GREEN[1], GREEN[2], a)
    for dy, w in [(0.3, .62), (-.05, .5), (-.38, .36)]:
        c.move_to(x - s * w, y + s * dy); c.line_to(x + s * w, y + s * dy); c.line_to(x, y + s * (dy - .55)); c.close_path(); c.fill()

def car(c, x, y, flip, bob):
    c.save(); c.translate(x, y + bob); c.scale(-1 if flip else 1, 1)
    c.set_source_rgba(0, 0, 0, .18); c.save(); c.scale(1, .3); c.arc(0, 30 - bob * 3, 15, 0, 7); c.fill(); c.restore()
    c.set_source_rgb(.95, .3, .3); rr(c, -15, -6, 30, 12, 4); c.fill(); rr(c, -9, -14, 17, 10, 4); c.fill()
    c.set_source_rgb(.85, .95, 1); rr(c, -6, -12, 5.5, 6, 1.5); c.fill(); rr(c, 1, -12, 5.5, 6, 1.5); c.fill()
    c.set_source_rgb(.2, .2, .25)
    for wx in (-8, 8): c.arc(wx, 6, 4.2, 0, 7); c.fill()
    c.set_source_rgb(.8, .8, .8)
    for wx in (-8, 8): c.arc(wx, 6, 1.6, 0, 7); c.fill()
    c.set_source_rgb(.25, .25, .3); c.set_line_width(1.3); c.move_to(-12, -6); c.line_to(-15, -26); c.stroke()   # the antenna, of course
    c.arc(-15, -26, 1.8, 0, 7); c.fill()
    c.set_source_rgb(1, .9, .4); c.arc(14, -1, 1.8, 0, 7); c.fill()
    c.restore()

def along(pts, u):
    seg = [math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1)]
    d = u * sum(seg)
    for k, L in enumerate(seg):
        if d <= L or k == len(seg) - 1:
            f = min(1, d / L) if L else 1
            a, b = pts[k], pts[k + 1]
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f), b[0] < a[0], k
        d -= L


# ------------------------------------------------------------------ the film
class Film:
    def __init__(self, parks, legs, cfg, args):
        self.parks, self.legs, self.cfg = parks, legs, cfg
        self.allq = [r for p in parks for r in p['q']]
        self.call = parks[0]['call'] or 'POTA'
        self.km = args.km or cfg.get('units') == 'km'
        self.timeline(); self.project(); self.stats(); self.background()

    # --- when things happen
    def timeline(self):
        n = len(self.allq)
        self.INTRO, self.ARR, self.HOLD, self.DRIVE, self.OUTRO = 2.6, 1.0, 0.9, 2.6, 6.5
        self.DT = min(0.36, max(0.12, 20 / n))
        t = self.INTRO
        for i, p in enumerate(self.parks):
            p['t_in'] = t; t += self.ARR if i == 0 else self.DRIVE; p['t_on'] = t
            for r in p['q']:
                t += self.DT; r['t'] = t
            t += self.HOLD; p['t_out'] = t
        self.T_OUT = t; self.TOTAL = t + self.OUTRO
        A = [(0, self.parks[0]['q'][0]['sec'] - 300)]
        for p in self.parks:
            A.append((p['t_on'], p['q'][0]['sec'] - 60)); A += [(r['t'], r['sec']) for r in p['q']]
        A.append((self.TOTAL, self.parks[-1]['q'][-1]['sec'] + 60))
        self.anchors = A

    def clock(self, t):
        s = self.anchors[-1][1]
        for (a, b), (c_, d) in zip(self.anchors, self.anchors[1:]):
            if t <= c_:
                s = b + (d - b) * (t - a) / max(1e-6, c_ - a); break
        return time.strftime('%H:%M', time.gmtime(s))

    # --- map projections
    def project(self):
        pts = [(p['lon'], p['lat']) for p in self.parks] + [(r['pos'][1], r['pos'][0]) for r in self.allq if r['pos']]
        v = np.array([[math.cos(math.radians(b)) * math.cos(math.radians(a)), math.cos(math.radians(b)) * math.sin(math.radians(a)),
                       math.sin(math.radians(b))] for a, b in pts]).mean(0)
        self.l0 = math.atan2(v[1], v[0]); self.p0 = math.atan2(v[2], math.hypot(v[0], v[1]))
        raw = [self.laea(*p) for p in pts]
        x0, x1 = min(p[0] for p in raw), max(p[0] for p in raw); y0, y1 = min(p[1] for p in raw), max(p[1] for p in raw)
        sx, sy = max(x1 - x0, .08), max(y1 - y0, .06)
        self.ms = min((W - PX - 110) / sx, (H - 110) / sy)
        self.mc = ((x0 + x1) / 2, (y0 + y1) / 2)
        for p in self.parks: p['xy'] = self.M(p['lon'], p['lat'])
        placed = []
        for p in self.parks:
            for r in p['q']:
                r['o'] = p['xy']; r['xy'] = None; r['dup'] = 0
                if not r['pos']: continue
                x, y = self.M(r['pos'][1], r['pos'][0])
                r['dup'] = sum(1 for q in placed if abs(q[0] - x) < 5 and abs(q[1] - y) < 5)
                placed.append((x, y))
                if r['dup']:                       # nudge contacts that land on the same spot
                    a = r['dup'] * 2.1; x += 8 * math.cos(a); y += 8 * math.sin(a)
                r['xy'] = (x, y)
        # local inset: fit the parks and the drive
        ip = [(p['lon'], p['lat']) for p in self.parks] + [q for leg in self.legs for q in leg]
        lo0, lo1 = min(p[0] for p in ip), max(p[0] for p in ip); la0, la1 = min(p[1] for p in ip), max(p[1] for p in ip)
        clat = (la0 + la1) / 2; k = math.cos(math.radians(clat))
        spanx = max((lo1 - lo0) * k * 1.45, 0.03); spany = max((la1 - la0) * 1.6, 0.03)
        if spanx / spany < IW / IH: spanx = spany * IW / IH
        else: spany = spanx * IH / IW
        self.ib = ((lo0 + lo1) / 2 - spanx / k / 2, (lo0 + lo1) / 2 + spanx / k / 2, clat - spany / 2, clat + spany / 2)

    def laea(self, lon, lat):
        """Lambert azimuthal equal-area, centred on the middle of the contacts."""
        l, p = math.radians(lon) - self.l0, math.radians(lat)
        cc = math.sin(self.p0) * math.sin(p) + math.cos(self.p0) * math.cos(p) * math.cos(l)
        if cc < -0.3: return None
        k = math.sqrt(2 / (1 + cc))
        return k * math.cos(p) * math.sin(l), -k * (math.cos(self.p0) * math.sin(p) - math.sin(self.p0) * math.cos(p) * math.cos(l))

    def M(self, lon, lat):
        q = self.laea(lon, lat)
        if q is None: return None
        return PX + (W - PX) / 2 + (q[0] - self.mc[0]) * self.ms, H / 2 + (q[1] - self.mc[1]) * self.ms

    def I(self, lon, lat):
        a, b, c_, d = self.ib
        return IX + (lon - a) / (b - a) * IW, IY + (d - lat) / (d - c_) * IH

    # --- the numbers on the closing card
    def stats(self):
        q = self.allq
        states = {r['state'] for r in q if r['us'] and r['state']}
        others = {r['country'] for r in q if not r['us'] and r['country']}
        far = max(q, key=lambda r: r['mi'])
        dist = far['mi'] * (1.609344 if self.km else 1)
        if states and others:
            where = 'states + ' + (next(iter(others)) if len(others) == 1 else '%d other countries' % len(others)); nwhere = len(states)
        elif states: where, nwhere = 'states', len(states)
        else: where, nwhere = 'countries', len(others)
        np_ = len(self.parks)
        self.rows = [(str(len(q)), 'contacts from %d park%s' % (np_, '' if np_ == 1 else 's')),
                     (str(sum(r['p2p'] for r in q)), 'park-to-park'), (str(nwhere), where),
                     ('{:,}'.format(round(dist)), '%s to the farthest, %s' % ('km' if self.km else 'miles', far['call']) +
                      (' (%s)' % (far['state'] or far['country']) if (far['state'] or far['country']) else ''))]
        self.bands = sorted({r['band'] for r in q}, key=lambda b: BANDS.index(b) if b in BANDS else 99)
        # put the closing card in the map corner that hides the fewest contacts
        cw, ch = 392, 196; best = None
        for cx, cy in [(PX + 22, H - ch - 22), (W - cw - 22, H - ch - 22), (PX + 22, 22), (W - cw - 22, 22)]:
            n = sum(1 for r in q if r['xy'] and cx - 10 < r['xy'][0] < cx + cw + 10 and cy - 10 < r['xy'][1] < cy + ch + 10)
            if best is None or n < best[0]: best = (n, cx, cy)
        self.card = (best[1], best[2], cw, ch)

    # --- everything that never moves, drawn once
    def background(self):
        cfg = self.cfg
        world = topo_features(from_tgz(WORLD_ATLAS, 'package/countries-50m.json'), 'countries')
        usa = from_tgz(US_ATLAS, 'package/counties-10m.json')
        states, counties = topo_features(usa, 'states'), topo_features(usa, 'counties')
        us_focus = all(p['ref'].upper().startswith(('US-', 'K-')) for p in self.parks)
        rest = [f for f in world if f['props'].get('name') != 'United States of America']
        s = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H); c = cairo.Context(s)
        c.set_source_rgb(1, .972, .925); c.paint()
        c.save(); c.rectangle(PX, 0, W - PX, H); c.clip()
        c.set_source_rgb(.80, .91, .96); c.paint()
        rect = (PX - 20, -20, W + 20, H + 20)
        poly_path(c, rest, self.M, rect)
        c.set_source_rgb(*((.93, .94, .88) if us_focus else (.87, .93, .80))); c.fill_preserve()
        c.set_source_rgb(*((.82, .86, .82) if us_focus else (1, 1, 1))); c.set_line_width(1); c.set_line_join(cairo.LINE_JOIN_ROUND); c.stroke()
        poly_path(c, states, self.M, rect)
        c.set_source_rgb(.87, .93, .80); c.fill_preserve(); c.set_source_rgb(1, 1, 1); c.set_line_width(1.2); c.stroke()
        c.restore()
        g = cairo.LinearGradient(PX, 0, PX + 14, 0); g.add_color_stop_rgba(0, 0, 0, 0, .13); g.add_color_stop_rgba(1, 0, 0, 0, 0)
        c.set_source(g); c.rectangle(PX, 0, 14, H); c.fill()
        # inset
        c.save(); rr(c, IX, IY, IW, IH, 16); c.clip()
        c.set_source_rgb(.74, .88, .96); c.paint()
        irect = (IX - 5, IY - 5, IX + IW + 5, IY + IH + 5)
        fine = None
        if cfg.get('inset_geojson'):
            try:
                src = cfg['inset_geojson']
                raw = cached('inset_' + re.sub(r'\W', '_', src)[-80:], lambda: fetch(src, 60)) if src.startswith('http') else open(src, 'rb').read()
                fine = geojson_features(json.loads(raw))
            except Exception as e:
                print('could not load inset_geojson (%s); using the built-in outline' % e)
        local = lambda feats: [dict(props=f['props'], polys=[po for po in f['polys'] if
                               max(q[0] for q in po[0]) > self.ib[0] - .5 and min(q[0] for q in po[0]) < self.ib[1] + .5 and
                               max(q[1] for q in po[0]) > self.ib[2] - .5 and min(q[1] for q in po[0]) < self.ib[3] + .5]) for f in feats]
        poly_path(c, local(fine) if fine else local(counties) + local(rest), self.I, irect)
        c.set_source_rgb(.86, .93, .78); c.fill_preserve(); c.set_source_rgb(.62, .76, .6); c.set_line_width(1); c.stroke()
        for lab, lon, lat in cfg.get('inset_labels', []):
            x, y = self.I(lon, lat)
            c.select_font_face(FONT, 0, 0); c.set_font_size(10.5); w = c.text_extents(lab)[4]
            text(c, lab, min(max(x, IX + w / 2 + 8), IX + IW - w / 2 - 8), y, 10.5, (.36, .5, .5), a=.95, align='c')
        c.restore()
        c.set_source_rgba(INK[0], INK[1], INK[2], .25); c.set_line_width(1.5); rr(c, IX, IY, IW, IH, 16); c.stroke()
        self.bg = s
        self.legs_xy = [[self.I(*q) for q in leg] for leg in self.legs]

    # --- one frame
    def draw(self, c, t):
        P, Q = self.parks, self.allq
        col_of = lambda r: BAND_COL.get(r['band'], (.5, .5, .5))
        c.set_source_surface(self.bg, 0, 0); c.paint()
        # ===== big map =====
        c.save(); c.rectangle(PX, 0, W - PX, H); c.clip(); c.set_line_cap(cairo.LINE_CAP_ROUND)
        done = [r for r in Q if r['xy'] and t >= r['t'] - 0.45]
        for r in done:
            u = ease((t - (r['t'] - 0.45)) / 0.45); age = t - r['t']; col = col_of(r)
            (x0, y0), (x1, y1) = r['o'], r['xy']
            d = math.hypot(x1 - x0, y1 - y0); mx, my = (x0 + x1) / 2, (y0 + y1) / 2 - d * 0.22
            ax, ay = x0 + (mx - x0) * u, y0 + (my - y0) * u; bx, by = mx + (x1 - mx) * u, my + (y1 - my) * u
            ex, ey = ax + (bx - ax) * u, ay + (by - ay) * u
            a = 0.95 if age < 0.6 else max(0.32, 0.95 - (age - 0.6) * 0.8)
            c.set_source_rgba(col[0], col[1], col[2], a); c.set_line_width(2.6 if age < 0.6 else 1.7)
            c.move_to(x0, y0); c.curve_to(x0 + (ax - x0) * 2 / 3, y0 + (ay - y0) * 2 / 3, ex + (ax - ex) * 2 / 3, ey + (ay - ey) * 2 / 3, ex, ey); c.stroke()
            if u < 1: c.arc(ex, ey, 3.5, 0, 7); c.fill()
        for r in done:
            age = t - r['t']
            if age < 0: continue
            col = col_of(r); x, y = r['xy']
            if age < 0.7:
                c.set_source_rgba(col[0], col[1], col[2], 0.7 * (1 - age / 0.7)); c.set_line_width(2); c.arc(x, y, 6 + 22 * ease(age / 0.7), 0, 7); c.stroke()
            s = back(age / 0.3)
            if r['p2p']:
                c.set_source_rgba(1, 1, 1, .95); c.arc(x, y, 8.5 * s, 0, 7); c.fill()
                c.set_source_rgb(*col); c.set_line_width(2); c.arc(x, y, 8.5 * s, 0, 7); c.stroke()
                if s > .5: tree(c, x, y - 1, 9 * s)
            else:
                c.set_source_rgb(1, 1, 1); c.arc(x, y, 6 * s, 0, 7); c.fill()
                c.set_source_rgb(*col); c.arc(x, y, 4.2 * s, 0, 7); c.fill()
        for r in done:                                # callsign labels on top
            age = t - r['t']
            if 0 <= age < 1.7 and t < self.T_OUT + 0.3:
                a = min(1, age / 0.15) * min(1, (1.7 - age) / 0.4)
                x, y = r['xy']; y -= 16 + (r['dup'] % 4) * 19
                c.select_font_face(FONT, 0, cairo.FONT_WEIGHT_BOLD); c.set_font_size(13); w = c.text_extents(r['call'])[4]
                x = min(max(x, PX + w / 2 + 12), W - w / 2 - 12); y = max(y, 24)
                c.set_source_rgba(1, 1, 1, .93 * a); rr(c, x - w / 2 - 7, y - 14, w + 14, 20, 10); c.fill()
                text(c, r['call'], x, y + 1, 13, INK, True, a, 'c')
        for p in P:                                   # where you were
            hx, hy = p['xy']
            if p['t_on'] <= t <= p['t_out']:
                for k in range(2):
                    ph = (t * 0.9 + k * .5) % 1
                    c.set_source_rgba(INK[0], INK[1], INK[2], .35 * (1 - ph)); c.set_line_width(1.6); c.arc(hx, hy, 6 + 26 * ph, 0, 7); c.stroke()
            c.set_source_rgb(1, 1, 1); c.arc(hx, hy, 7.5, 0, 7); c.fill()
            c.set_source_rgb(*INK); c.arc(hx, hy, 5, 0, 7); c.fill()
        c.restore()

        # ===== header =====
        size = 38
        c.select_font_face(FONT, 0, cairo.FONT_WEIGHT_BOLD); c.set_font_size(size)
        while c.text_extents(self.call)[4] > 170 and size > 18: size -= 2; c.set_font_size(size)
        w = text(c, self.call, 20, 50, size, INK, True)
        text(c, 'Parks on the Air rove' if len(P) > 1 else 'Parks on the Air', 30 + w, 34, 14, INK, True)
        sub = time.strftime('%a %d %b %Y', time.gmtime(P[0]['q'][0]['sec'])).replace(' 0', ' ')
        text(c, sub + (' · ' + self.cfg['place'] if self.cfg.get('place') else ''), 30 + w, 54, 13, INK, a=.7)
        text(c, 'THE DRIVE' if len(P) > 1 else 'THE PARK', 20, 82, 10, INK, True, .5)

        # ===== inset =====
        c.save(); rr(c, IX, IY, IW, IH, 16); c.clip()
        c.set_line_cap(cairo.LINE_CAP_ROUND); c.set_line_join(cairo.LINE_JOIN_ROUND)
        carpos = None
        for i, pts in enumerate(self.legs_xy):
            nxt = P[i + 1]; u = ease((t - nxt['t_in']) / (self.DRIVE - 0.25))
            c.set_source_rgba(INK[0], INK[1], INK[2], .28); c.set_line_width(2); c.set_dash([1, 6])
            c.move_to(*pts[0]); [c.line_to(*q) for q in pts[1:]]; c.stroke(); c.set_dash([])
            if u > 0:
                pos, flip, k = along(pts, u)
                c.set_source_rgb(.95, .45, .3); c.set_line_width(3.5)
                c.move_to(*pts[0]); [c.line_to(*q) for q in pts[1:k + 1]]; c.line_to(*pos); c.stroke()
                if nxt['t_in'] <= t < nxt['t_on'] + 0.05: carpos = (pos, flip)
        for i, p in enumerate(P):
            x, y = self.I(p['lon'], p['lat'])
            vis = back((t - (p['t_on'] - 0.6)) / 0.45) if i else back((t - (p['t_in'] + .1)) / 0.5)
            active = p['t_on'] <= t <= p['t_out']
            if active:
                for k in range(2):
                    ph = (t * 0.9 + k * .5) % 1
                    c.set_source_rgba(GREEN[0], GREEN[1], GREEN[2], .5 * (1 - ph)); c.set_line_width(2); c.arc(x, y, 9 + 24 * ph, 0, 7); c.stroke()
            if vis <= 0:
                c.set_source_rgba(1, 1, 1, .9); c.arc(x, y, 5, 0, 7); c.fill()
                c.set_source_rgba(INK[0], INK[1], INK[2], .45); c.set_line_width(1.5); c.arc(x, y, 5, 0, 7); c.stroke()
            else:
                R = 11 * vis
                c.set_source_rgb(1, 1, 1); c.arc(x, y, R + 2.5, 0, 7); c.fill()
                c.set_source_rgb(*GREEN); c.arc(x, y, R, 0, 7); c.fill()
                if vis > .6: text(c, str(i + 1), x, y + 5, 13, (1, 1, 1), True, 1, 'c')
        if carpos:
            (x, y), flip = carpos; car(c, x, y - 14, flip, math.sin(t * 22) * 0.9)
        c.restore()

        # ===== list of stops =====
        y0 = 384; text(c, 'THE STOPS' if len(P) > 1 else 'THE STOP', 20, y0, 10, INK, True, .5)
        rh = min(54, 216 / len(P)); k = max(.5, rh / 54)
        hm = lambda s: time.strftime('%H:%M', time.gmtime(s))
        for i, p in enumerate(P):
            y = y0 + 10 + i * rh
            active = p['t_on'] <= t <= p['t_out']; started = t >= p['t_on']
            n = sum(1 for r in p['q'] if t >= r['t'])
            if active:
                c.set_source_rgba(GREEN[0], GREEN[1], GREEN[2], .13); rr(c, 12, y, 376, rh - 6 * k, 12 * k); c.fill()
            a = 1 if started else .38; g = GREEN if started else INK
            c.set_source_rgba(g[0], g[1], g[2], a); c.arc(36, y + 24 * k, 13 * k, 0, 7); c.fill()
            text(c, str(i + 1), 36, y + 29.5 * k, 14 * k, (1, 1, 1), True, 1, 'c')
            text(c, p['name'][:30], 60, y + 21 * k, 16 * k, INK, True, a)
            text(c, '%s · %s–%s UTC' % (p['ref'], hm(p['q'][0]['sec']), hm(p['q'][-1]['sec'])), 60, y + 39 * k, 11.5 * k, INK, a=a * .7)
            if started:
                pop = max([1 - (t - r['t']) / .25 for r in p['q'] if 0 <= t - r['t'] < .25], default=0)
                text(c, str(n), 372, y + 32 * k, (24 + 5 * pop) * k, GREEN if n >= 10 else INK, True, 1, 'r')
        # ===== totals, clock, legend =====
        y = 618
        c.set_source_rgba(INK[0], INK[1], INK[2], .12); c.set_line_width(1); c.move_to(20, y - 8); c.line_to(380, y - 8); c.stroke()
        n = sum(1 for r in Q if t >= r['t'])
        pop = max([1 - (t - r['t']) / .25 for r in Q if 0 <= t - r['t'] < .25], default=0)
        w = text(c, str(n), 20, y + 46, 46 + 6 * pop, INK, True)
        text(c, 'contacts', max(96, 32 + w), y + 28, 14, INK, True)
        text(c, 'and counting' if t < self.T_OUT else 'in the log', max(96, 32 + w), y + 46, 12, INK, a=.6)
        text(c, self.clock(t), 380, y + 38, 30, INK, True, 1, 'r'); text(c, 'UTC', 380, y + 54, 10, INK, True, .5, 'r')
        x = 26
        for b in self.bands[:4]:
            c.set_source_rgb(*BAND_COL.get(b, (.5, .5, .5))); c.arc(x, 696, 5, 0, 7); c.fill()
            x += 10 + text(c, b.replace('m', ' m'), x + 10, 700, 11.5, INK, a=.8) + 16
        if any(r['p2p'] for r in Q):
            tree(c, x + 4, 695, 9); text(c, 'park-to-park', x + 15, 700, 11.5, INK, a=.8)

        # ===== opening card =====
        if t < self.INTRO + 0.2:
            a = min(1, t / 0.4) * (1 - ease((t - (self.INTRO - 0.5)) / 0.6))
            cx, cy = PX + (W - PX) / 2, H * 0.64; np_ = len(P)
            title = self.cfg.get('title') or ('%s parks, one rove' % (NUMWORD[np_] if np_ <= 10 else np_) if np_ > 1 else P[0]['name'])
            tag = self.cfg.get('tagline') or 'Every contact, in the order it went in the log'
            c.set_source_rgba(1, 1, 1, .94 * a); rr(c, cx - 250, cy - 70, 500, 140, 26); c.fill()
            text(c, title, cx, cy - 14, 30, INK, True, a, 'c'); text(c, tag, cx, cy + 18, 14, INK, a=a * .75, align='c')
            for k in range(np_ if np_ <= 12 else 12): tree(c, cx + (k - (min(np_, 12) - 1) / 2) * 26, cy + 44, 11, a)
        # ===== closing card =====
        if t > self.T_OUT + 0.3:
            u = back((t - self.T_OUT - 0.3) / 0.6); a = min(1, (t - self.T_OUT - 0.3) / 0.4)
            cx, cy, cw, ch = self.card; cy += (1 - u) * 40
            c.set_source_rgba(0, 0, 0, .10 * a); rr(c, cx + 3, cy + 5, cw, ch, 22); c.fill()
            c.set_source_rgba(1, 1, 1, .96 * a); rr(c, cx, cy, cw, ch, 22); c.fill()
            text(c, 'What a rove!' if len(P) > 1 else 'Activated!', cx + 22, cy + 38, 24, INK, True, a)
            for k, (v, lab) in enumerate(self.rows):
                aa = a * ease((t - self.T_OUT - 0.7 - k * .35) / 0.35); yy = cy + 72 + k * 31
                text(c, v, cx + 82, yy, 20, GREEN, True, aa, 'r'); text(c, lab, cx + 94, yy - 2, 13.5, INK, a=aa * .85)

    # --- output
    def audio(self, path):
        sr = 44100; a = np.zeros(int(self.TOTAL * sr) + sr, dtype=np.float32)
        for r in self.allq:
            f = BAND_HZ.get(r['band'], 740); n = int(.35 * sr); x = np.arange(n) / sr
            ping = (np.sin(2 * np.pi * f * x) + .3 * np.sin(4 * np.pi * f * x)) * np.exp(-x * 14) * .16
            ping[:60] *= np.linspace(0, 1, 60)
            i = int(r['t'] * sr); a[i:i + n] += ping
        with wave.open(path, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
            w.writeframes((np.clip(a[:int(self.TOTAL * sr)], -1, 1) * 32767).astype(np.int16).tobytes())

    def render(self, out, sound=True):
        ff = shutil.which('ffmpeg')
        if not ff:
            try:
                import imageio_ffmpeg; ff = imageio_ffmpeg.get_ffmpeg_exe()
            except ImportError:
                sys.exit('ffmpeg not found: install it, or run  pip install imageio-ffmpeg')
        tmp = out + '.tmp.mp4'; wav = out + '.tmp.wav'
        cmd = [ff, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr0', '-s', '%dx%d' % (W, H), '-r', str(FPS), '-i', '-']
        if sound:
            self.audio(wav); cmd += ['-i', wav, '-c:a', 'aac', '-b:a', '128k', '-shortest']
        cmd += ['-c:v', 'libx264', '-crf', '18', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', tmp]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        s = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H); c = cairo.Context(s)
        nf = round(self.TOTAL * FPS)
        for f in range(nf):
            self.draw(c, f / FPS); s.flush(); p.stdin.write(bytes(s.get_data()))
            if f % 150 == 0: print('\rrendering %d%%' % (100 * f // nf), end='', flush=True)
        p.stdin.close()
        ok = p.wait() == 0
        if sound and os.path.exists(wav): os.remove(wav)
        if not ok: sys.exit('\nffmpeg failed')
        os.replace(tmp, out); print('\rwrote %s (%.0f s)' % (out, self.TOTAL))


def main():
    ap = argparse.ArgumentParser(description='Animated map video from POTA ADIF logs.', epilog='See the top of this file for the --config keys.')
    ap.add_argument('adif', nargs='+'); ap.add_argument('-o', '--out', default='rove.mp4')
    ap.add_argument('--config'); ap.add_argument('--track'); ap.add_argument('--roads', action='store_true')
    ap.add_argument('--km', action='store_true'); ap.add_argument('--no-sound', action='store_true')
    ap.add_argument('--stills', nargs='+', type=float)
    args = ap.parse_args()
    cfg = json.load(open(args.config, encoding='utf-8')) if args.config else {}
    parks = load(args.adif, cfg)
    legs = make_legs(parks, cfg, args)
    film = Film(parks, legs, cfg, args)
    nopos = [r['call'] for r in film.allq if not r['xy']]
    print('%d contacts from %d parks: %s' % (len(film.allq), len(parks), ', '.join('%s %s (%d)' % (p['ref'], p['name'], len(p['q'])) for p in parks)))
    if nopos: print('counted but not drawn (no position in the log):', ', '.join(nopos))
    if args.stills:
        for ts in args.stills:
            s = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H); film.draw(cairo.Context(s), ts)
            name = '%s_%05.1f.png' % (os.path.splitext(args.out)[0], ts); s.write_to_png(name); print('wrote', name)
    else:
        film.render(args.out, not args.no_sound)

if __name__ == '__main__':
    main()
