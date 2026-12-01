#!/usr/bin/env python3
"""Njord Weather - wind map data from NOAA HRRR (build 64).

Run hourly by .github/workflows/wind.yml. Takes the newest complete HRRR
CONUS run from NOAA's public bucket (noaa-hrrr-bdp-pds on AWS), fetches only
the 10 m U and V wind fields of a few forecast hours (HTTP range requests
guided by each file's .idx - a few MB instead of ~150 MB per hour), turns
them into earth-relative winds on a 0.25 degree lat/lon grid over the lower
48 and writes, into the output folder:

  wind-YYYYMMDDHH-fFF.png  one per forecast hour, 8-bit RGBA:
                           R = U (west->east), G = V (south->north), both
                           byte = round(127.5 + 127.5 * value / SCALE), SCALE = 40 m/s;
                           B = 0 outside HRRR's domain; inside it the sea-level
                           pressure, byte = round((hPa - 950) / 0.5) + 1 clipped
                           to 1..254 (950 to 1076.5 hPa), or 255 where the
                           pressure field was missing (build 64: pressure map);
                           A = 255 (always opaque: canvases premultiply alpha)
                           row 0 is the north edge, column 0 the west edge.
  manifest.json            grid, scale, run time and the hour files.

usage: hrrr_wind.py OUT_DIR [--skip-run YYYYMMDDHH] [--hours 0,3,...]
  --skip-run   the run already published; exit code 3 ("nothing new") if
               the newest complete run is that one.
Exit codes: 0 written, 3 nothing new, 1 no complete run could be fetched.

Needs numpy and pygrib (pip install numpy pygrib; pygrib's wheels carry ecCodes).
"""
import datetime as dt
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib

import numpy as np

BUCKET = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
HOURS = [0, 3, 6, 9, 12, 15, 18]           # every HRRR run reaches f18
WEST, EAST, SOUTH, NORTH, STEP = -125.0, -66.0, 24.0, 50.0, 0.25
NX = int(round((EAST - WEST) / STEP)) + 1   # 237
NY = int(round((NORTH - SOUTH) / STEP)) + 1 # 105
SCALE = 40.0                                # m/s at byte 0 / 255
LOOKBACK = 8                                # hours of runs to try, newest first
UA = "NjordWeather-wind/1.0 (https://longshiplabs.llc)"
FIELDS = ("UGRD:10 m above ground", "VGRD:10 m above ground")
PFIELD = "MSLMA:mean sea level"             # HRRR's sea-level pressure (MAPS reduction), Pa
PBASE, PSTEP = 950.0, 0.5                   # hPa at byte 1, hPa per byte


# ---------- HTTP ----------

def http(url, rng=None, method="GET", tries=3):
    """bytes of url (or of a byte range); None on 404/403 (not there yet)"""
    for k in range(tries):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
        if rng:
            req.add_header("Range", "bytes=%d-%s" % (rng[0], "" if rng[1] is None else rng[1]))
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read() if method == "GET" else b""
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None             # S3 says 403 for a key that doesn't exist yet
            err = e
        except Exception as e:          # network hiccup: try again
            err = e
        time.sleep(2 + 3 * k)
    raise RuntimeError("%s: %s" % (url, err))


def run_url(run, f):
    return "%s/hrrr.%s/conus/hrrr.t%02dz.wrfsfcf%02d.grib2" % (BUCKET, run.strftime("%Y%m%d"), run.hour, f)


def idx_ranges(idx_text, fields=FIELDS):
    """byte ranges [start, end] (end None = to the end of file) of the wanted
    fields, from a wgrib2 .idx: "n:offset:d=YYYYMMDDHH:VAR:LEVEL:FCST:" """
    rows = []
    for line in idx_text.splitlines():
        p = line.split(":")
        if len(p) >= 5 and p[1].isdigit():
            rows.append((int(p[1]), p[3] + ":" + p[4]))
    out = {}
    for i, (off, key) in enumerate(rows):
        if key in fields and key not in out:
            # the next message that starts further on (sub-messages "n.2" share an offset)
            nxt = next((o for o, _ in rows[i + 1:] if o > off), None)
            out[key] = [off, nxt - 1 if nxt is not None else None]
    missing = [f for f in fields if f not in out]
    if missing:
        raise ValueError("idx lacks " + ", ".join(missing))
    return [out[f] for f in fields]


def candidate_runs(now):
    """HRRR cycles from the newest that could exist back LOOKBACK hours"""
    top = now.replace(minute=0, second=0, microsecond=0)
    return [top - dt.timedelta(hours=h) for h in range(1, LOOKBACK + 1)]


def complete(run, hours, head=None):
    """a run is complete for us when its last wanted hour's .idx exists"""
    head = head or (lambda u: http(u, method="HEAD") is not None)
    return head(run_url(run, max(hours)) + ".idx")


def fetch_uv_grib(run, f, get=http):
    """the U and V GRIB2 messages of one hour, and sea-level pressure when the
    .idx has it (the map still works without), as one small GRIB2 file"""
    idx = get(run_url(run, f) + ".idx")
    if idx is None:
        raise RuntimeError("no idx for f%02d" % f)
    text = idx.decode("utf-8", "replace")
    rngs = idx_ranges(text)
    try:
        rngs += idx_ranges(text, (PFIELD,))
    except ValueError:
        print("f%02d: no %s in the idx; wind only" % (f, PFIELD))
    parts = []
    for rng in rngs:
        b = get(run_url(run, f), rng=rng)
        if not b or b[:4] != b"GRIB":
            raise RuntimeError("bad GRIB range for f%02d" % f)
        parts.append(b)
    return b"".join(parts)


# ---------- decode ----------

def decode(grib_bytes, tmp):
    """(u, v, lats, lons, lov, latin1, grid_relative, p_hPa or None)"""
    import pygrib                       # only needed for real data
    with open(tmp, "wb") as fh:
        fh.write(grib_bytes)
    g = pygrib.open(tmp)
    msgs = list(g)
    g.close()
    u = next(m for m in msgs if m.shortName in ("10u", "u", "ugrd") or "U component" in m.name)
    v = next(m for m in msgs if m.shortName in ("10v", "v", "vgrd") or "V component" in m.name)
    pm = next((m for m in msgs if m.shortName in ("mslma", "prmsl", "msl") or "sea level" in m.name.lower()), None)
    lats, lons = u.latlons()
    try:
        rel = bool(u["uvRelativeToGrid"])
    except Exception:
        rel = True                      # HRRR's winds are grid-relative
    p = np.asarray(pm.values, dtype=np.float64) / 100.0 if pm is not None else None
    return (np.asarray(u.values, dtype=np.float64), np.asarray(v.values, dtype=np.float64),
            lats, lons, float(u["LoVInDegrees"]), float(u["Latin1InDegrees"]), rel, p)


# ---------- regrid ----------

def to_earth(u, v, lons, lov, latin1):
    """HRRR's Lambert conformal grid-relative winds -> east/north
    (NCEP's rotation: angle = cone * (lon - LoV), cone = sin(latin1) for a
    tangent cone; HRRR has Latin1 = Latin2 = 38.5)"""
    cone = np.sin(np.radians(latin1))
    d = ((lons - lov + 180.0) % 360.0) - 180.0
    a = np.radians(cone * d)
    s, c = np.sin(a), np.cos(a)
    return c * u + s * v, -s * u + c * v


class Binner:
    """averages the 3 km points falling in each 0.25 degree cell (~60 each),
    which smooths as it shrinks; the bins are worked out once per grid"""
    def __init__(self, lats, lons):
        lo = ((lons + 180.0) % 360.0) - 180.0
        i = np.rint((lo - WEST) / STEP).astype(np.int64)
        j = np.rint((NORTH - lats) / STEP).astype(np.int64)
        ok = (i >= 0) & (i < NX) & (j >= 0) & (j < NY)
        self.ok = ok.ravel()
        self.cell = (j * NX + i).ravel()[self.ok]
        self.n = np.bincount(self.cell, minlength=NX * NY).astype(np.float64)

    def mean(self, a):
        s = np.bincount(self.cell, weights=np.asarray(a).ravel()[self.ok], minlength=NX * NY)
        with np.errstate(invalid="ignore", divide="ignore"):
            m = s / self.n
        return m.reshape(NY, NX)

    @property
    def mask(self):
        return (self.n > 0).reshape(NY, NX)


def encode_rgba(u, v, mask, p=None):
    q = lambda x: np.clip(np.rint(127.5 + 127.5 * np.nan_to_num(x) / SCALE), 0, 255).astype(np.uint8)
    rgba = np.zeros(np.shape(u) + (4,), dtype=np.uint8)  # (NY, NX) here; the GFS job reuses it
    rgba[..., 0] = np.where(mask, q(u), 128)
    rgba[..., 1] = np.where(mask, q(v), 128)
    if p is None:
        rgba[..., 2] = np.where(mask, 255, 0)
    else:
        pb = np.clip(np.rint((np.nan_to_num(p, nan=1013.0) - PBASE) / PSTEP) + 1, 1, 254).astype(np.uint8)
        rgba[..., 2] = np.where(mask, pb, 0)
    rgba[..., 3] = 255
    return rgba


def png(rgba):
    """a plain RGBA PNG (no gamma/colour chunks, so browsers don't alter the bytes)"""
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%MZ")


def manifest(run, hours, pres=False):
    m = {
        "v": 1, "source": "NOAA HRRR", "run": iso(run), "made": iso(dt.datetime.now(dt.timezone.utc)),
        "grid": {"west": WEST, "north": NORTH, "east": EAST, "south": SOUTH, "step": STEP, "nx": NX, "ny": NY},
        "scale": SCALE,
        "encoding": "R=U, G=V: m/s = (byte - 127.5) / 127.5 * scale; B=255 where there is data; row 0 = north",
        "hours": [{"f": f, "valid": iso(run + dt.timedelta(hours=f)), "file": name(run, f)} for f in hours],
    }
    if pres:
        m["pres"] = {"base": PBASE, "step": PSTEP,
                     "encoding": "B: 0 = no data; 1..254 = hPa = base + (byte - 1) * step; 255 = no pressure"}
    return m


def name(run, f):
    return "wind-%s-f%02d.png" % (run.strftime("%Y%m%d%H"), f)


# ---------- main ----------

def build(run, hours, out, get=http, dec=decode):
    """fetch, decode and write one run; raises if any hour fails"""
    binner, files, pres = None, [], True
    tmp = os.path.join(out, ".tmp.grib2")
    for f in hours:
        t0 = time.time()
        g = fetch_uv_grib(run, f, get)
        u, v, lats, lons, lov, latin1, rel, p = dec(g, tmp)
        if rel:
            u, v = to_earth(u, v, lons, lov, latin1)
        if binner is None:
            binner = Binner(lats, lons)
        pres = pres and p is not None
        data = png(encode_rgba(binner.mean(u), binner.mean(v), binner.mask, binner.mean(p) if p is not None else None))
        p = os.path.join(out, name(run, f))
        with open(p, "wb") as fh:
            fh.write(data)
        files.append(p)
        print("f%02d: %d KB GRIB -> %d KB PNG in %.1f s" % (f, len(g) // 1024, len(data) // 1024, time.time() - t0))
    if os.path.exists(tmp):
        os.remove(tmp)
    m = manifest(run, hours, pres)
    with open(os.path.join(out, "manifest.json"), "w") as fh:
        json.dump(m, fh, separators=(",", ":"))
    return m


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    out = argv[1]
    skip = argv[argv.index("--skip-run") + 1] if "--skip-run" in argv else ""
    hours = [int(x) for x in argv[argv.index("--hours") + 1].split(",")] if "--hours" in argv else HOURS
    os.makedirs(out, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    for run in candidate_runs(now):
        tag = run.strftime("%Y%m%d%H")
        if not complete(run, hours):
            print("run %s: not complete yet" % tag)
            continue
        if tag == skip:
            print("run %s is already published - nothing new" % tag)
            return 3
        try:
            m = build(run, hours, out)
            print("run %s: wrote %d hours" % (tag, len(m["hours"])))
            return 0
        except Exception as e:          # e.g. a file vanished or came back broken: try the run before
            print("run %s failed: %s" % (tag, e))
            for fn in os.listdir(out):
                if fn.startswith("wind-" + tag) or fn == "manifest.json":
                    os.remove(os.path.join(out, fn))
    print("no complete HRRR run in the last %d hours" % LOOKBACK)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
