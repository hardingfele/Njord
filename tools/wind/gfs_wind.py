#!/usr/bin/env python3
"""Njord Weather - worldwide wind map data from NOAA GFS (build 64).

Run by .github/workflows/wind.yml next to hrrr_wind.py. Takes the newest
complete GFS cycle (00/06/12/18 UTC) from NOAA's public bucket
(noaa-gfs-bdp-pds on AWS), fetches only the 10 m U/V winds and the sea-level
pressure (PRMSL) of f000-f018 every 3 h (HTTP range requests guided by each
file's .idx), shrinks GFS's 0.25 degree global grid to 0.5 degree and writes,
into the output folder:

  gwind-YYYYMMDDHH-fFF.png  one per forecast hour, the same encoding as the
                            HRRR files (see hrrr_wind.py): R = U, G = V
                            (+-40 m/s), B = sea-level pressure (1..254 =
                            950 + (byte - 1) * 0.5 hPa, 255 = no pressure,
                            0 = no data), A = 255. 720 x 361 pixels:
                            column 0 = 180W, column 719 = 179.5E,
                            row 0 = 90N, row 360 = 90S.
  global-manifest.json      same shape as HRRR's manifest.json.

GFS winds on its regular lat/lon grid are already earth-relative.

usage: gfs_wind.py OUT_DIR [--skip-run YYYYMMDDHH] [--hours 0,3,...]
  --skip-run   the cycle already published; exit code 3 ("nothing new") if
               the newest complete cycle is that one (or older).
Exit codes: 0 written, 3 nothing new, 1 no complete cycle could be fetched.
"""
import datetime as dt
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr_wind as H  # noqa: E402  (shares HTTP, .idx parsing, encoding, PNG)

BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
HOURS = [0, 3, 6, 9, 12, 15, 18]            # matches the HRRR set
WEST, EAST, SOUTH, NORTH, STEP = -180.0, 179.5, -90.0, 90.0, 0.5
NX = int(round((EAST - WEST) / STEP)) + 1    # 720
NY = int(round((NORTH - SOUTH) / STEP)) + 1  # 361
SRC_NY, SRC_NX, SRC_STEP = 721, 1440, 0.25   # GFS 0p25: 90N..90S, 0E..359.75E
CYCLES = 4                                   # cycles to try, newest first (~18-24 h back)
SCALE = H.SCALE
FIELDS = ("UGRD:10 m above ground", "VGRD:10 m above ground")
PFIELD = "PRMSL:mean sea level"              # Pa
PBASE, PSTEP = H.PBASE, H.PSTEP
MANIFEST = "global-manifest.json"
PREFIX = "gwind"


def run_url(run, f):
    return "%s/gfs.%s/%02d/atmos/gfs.t%02dz.pgrb2.0p25.f%03d" % (
        BUCKET, run.strftime("%Y%m%d"), run.hour, run.hour, f)


def candidate_runs(now):
    """GFS cycles from the newest that could exist, back CYCLES cycles"""
    top = now.replace(hour=now.hour - now.hour % 6, minute=0, second=0, microsecond=0)
    return [top - dt.timedelta(hours=6 * k) for k in range(CYCLES)]


def complete(run, hours, head=None):
    """a cycle is complete for us when its last wanted hour's .idx exists"""
    head = head or (lambda u: H.http(u, method="HEAD") is not None)
    return head(run_url(run, max(hours)) + ".idx")


def check_idx(text, run, f, keys):
    """make sure the .idx rows we use belong to this cycle and forecast hour -
    a wrong guess about the bucket's layout must fail here, not publish garbage"""
    want_d = "d=" + run.strftime("%Y%m%d%H")
    want_t = ("anl", "0 hour fcst") if f == 0 else ("%d hour fcst" % f,)
    seen = {}
    for line in text.splitlines():
        p = line.split(":")
        if len(p) >= 6 and p[1].isdigit():
            seen.setdefault(p[3] + ":" + p[4], (p[2], p[5]))
    for k in keys:
        if k not in seen:
            raise ValueError("idx f%03d lacks %s" % (f, k))
        d, t = seen[k]
        if d != want_d or t not in want_t:
            raise ValueError("idx f%03d: %s is %s / %s, expected %s / %s" % (f, k, d, t, want_d, want_t[0]))


def fetch_grib(run, f, get=H.http):
    """U, V and (when the .idx has it) PRMSL of one hour as one small GRIB2 file"""
    idx = get(run_url(run, f) + ".idx")
    if idx is None:
        raise RuntimeError("no idx for f%03d (%s.idx)" % (f, run_url(run, f)))
    text = idx.decode("utf-8", "replace")
    check_idx(text, run, f, FIELDS)
    rngs = H.idx_ranges(text, FIELDS)
    try:
        check_idx(text, run, f, (PFIELD,))
        rngs += H.idx_ranges(text, (PFIELD,))
    except ValueError as e:
        print("f%03d: %s; wind only" % (f, e))
    parts = []
    for rng in rngs:
        if rng[1] is not None and rng[1] < rng[0]:
            raise RuntimeError("bad idx range %s for f%03d" % (rng, f))
        b = get(run_url(run, f), rng=rng)
        if not b or b[:4] != b"GRIB" or b[7:8] != b"\x02":
            raise RuntimeError("bad GRIB2 range for f%03d" % f)
        parts.append(b)
    return b"".join(parts)


# ---------- decode ----------

def decode(grib_bytes, tmp):
    """(u, v, lats, lons, p_hPa or None) - mirrors hrrr_wind.decode"""
    import pygrib                       # only needed for real data
    with open(tmp, "wb") as fh:
        fh.write(grib_bytes)
    g = pygrib.open(tmp)
    msgs = list(g)
    g.close()
    u = next(m for m in msgs if m.shortName in ("10u", "u", "ugrd") or "U component" in m.name)
    v = next(m for m in msgs if m.shortName in ("10v", "v", "vgrd") or "V component" in m.name)
    pm = next((m for m in msgs if m.shortName in ("prmsl", "msl") or "sea level" in m.name.lower()), None)
    if u.gridType != "regular_ll":
        raise RuntimeError("GFS grid is %s, expected regular_ll" % u.gridType)
    lats, lons = u.latlons()
    p = np.asarray(pm.values, dtype=np.float64) / 100.0 if pm is not None else None
    return np.asarray(u.values, dtype=np.float64), np.asarray(v.values, dtype=np.float64), lats, lons, p


# ---------- regrid ----------

def check_grid(lats, lons):
    """True if the rows run south->north (to be flipped); raises on any grid
    other than GFS's 0.25 degree global one"""
    lats, lons = np.asarray(lats), np.asarray(lons)
    if lats.shape != (SRC_NY, SRC_NX) or lons.shape != (SRC_NY, SRC_NX):
        raise ValueError("GFS grid is %s, expected %d x %d" % (lats.shape, SRC_NY, SRC_NX))
    if abs(lons[0, 0] % 360.0) > 1e-3 or abs((lons[0, 1] - lons[0, 0]) % 360.0 - SRC_STEP) > 1e-3:
        raise ValueError("GFS longitudes start %.3f step %.3f, expected 0 / 0.25" % (lons[0, 0], lons[0, 1] - lons[0, 0]))
    if abs(lats[0, 0] - 90.0) < 1e-3 and abs(lats[-1, 0] + 90.0) < 1e-3:
        return False
    if abs(lats[0, 0] + 90.0) < 1e-3 and abs(lats[-1, 0] - 90.0) < 1e-3:
        return True
    raise ValueError("GFS latitudes run %.3f..%.3f, expected 90..-90" % (lats[0, 0], lats[-1, 0]))


def to_half_degree(a, flip=False):
    """0.25 degree, 90N..90S x 0E..359.75E -> 0.5 degree, 90N..90S x 180W..179.5E.
    A 1-2-1 average in each direction centred on every second point (so each
    output value is the mean of the 3 x 3 neighbourhood around its own grid
    point, weights 1-2-1), longitudes wrapping round, then the 180 degrees
    east of 180W rolled to the front."""
    a = np.asarray(a, dtype=np.float64)
    if flip:
        a = a[::-1]
    s = 0.5 * a + 0.25 * (np.roll(a, 1, axis=1) + np.roll(a, -1, axis=1))
    up = np.vstack([s[:1], s[:-1]])
    dn = np.vstack([s[1:], s[-1:]])
    s = 0.5 * s + 0.25 * (up + dn)
    half = s[::2, ::2]                          # (361, 720): lon 0 .. 359.5
    return np.roll(half, NX // 2, axis=1)       # column 0 = lon 180 = 180W


def iso(t):
    return H.iso(t)


def name(run, f):
    return "%s-%s-f%02d.png" % (PREFIX, run.strftime("%Y%m%d%H"), f)


def manifest(run, hours, pres=False):
    m = {
        "v": 1, "source": "NOAA GFS", "run": iso(run), "made": iso(dt.datetime.now(dt.timezone.utc)),
        "grid": {"west": WEST, "north": NORTH, "east": EAST, "south": SOUTH, "step": STEP, "nx": NX, "ny": NY,
                 "wrap": True},
        "scale": SCALE,
        "encoding": "R=U, G=V: m/s = (byte - 127.5) / 127.5 * scale; B=255 where there is data; row 0 = north; "
                    "column 0 = west (180W), the east edge wraps round to it",
        "hours": [{"f": f, "valid": iso(run + dt.timedelta(hours=f)), "file": name(run, f)} for f in hours],
    }
    if pres:
        m["pres"] = {"base": PBASE, "step": PSTEP,
                     "encoding": "B: 0 = no data; 1..254 = hPa = base + (byte - 1) * step; 255 = no pressure"}
    return m


# ---------- main ----------

def build(run, hours, out, get=H.http, dec=decode):
    """fetch, decode and write one cycle; raises if any hour fails"""
    files, pres = [], True
    tmp = os.path.join(out, ".tmp.grib2")
    for f in hours:
        t0 = time.time()
        g = fetch_grib(run, f, get)
        u, v, lats, lons, p = dec(g, tmp)
        flip = check_grid(lats, lons)
        u, v = to_half_degree(u, flip), to_half_degree(v, flip)
        mask = np.isfinite(u) & np.isfinite(v)
        if mask.mean() < 0.99:
            raise RuntimeError("f%03d: only %.0f%% of the globe has wind" % (f, 100 * mask.mean()))
        ph = to_half_degree(p, flip) if p is not None else None
        pres = pres and ph is not None
        rgba = H.encode_rgba(u, v, mask, ph)
        if ph is not None:
            rgba[..., 2] = np.where(mask & ~np.isfinite(ph), 255, rgba[..., 2])
        data = H.png(rgba)
        path = os.path.join(out, name(run, f))
        with open(path, "wb") as fh:
            fh.write(data)
        files.append(path)
        print("f%03d: %d KB GRIB -> %d KB PNG in %.1f s" % (f, len(g) // 1024, len(data) // 1024, time.time() - t0))
    if os.path.exists(tmp):
        os.remove(tmp)
    m = manifest(run, hours, pres)
    with open(os.path.join(out, MANIFEST), "w") as fh:
        json.dump(m, fh, separators=(",", ":"))
    return m


def main(argv, now=None, head=None, get=H.http, dec=decode):
    if len(argv) < 2:
        sys.exit(__doc__)
    out = argv[1]
    skip = argv[argv.index("--skip-run") + 1] if "--skip-run" in argv else ""
    hours = [int(x) for x in argv[argv.index("--hours") + 1].split(",")] if "--hours" in argv else HOURS
    os.makedirs(out, exist_ok=True)
    now = now or dt.datetime.now(dt.timezone.utc)
    for run in candidate_runs(now):
        tag = run.strftime("%Y%m%d%H")
        if skip and tag <= skip:
            print("GFS cycle %s: the published one is %s - nothing new" % (tag, skip))
            return 3
        if not complete(run, hours, head):
            print("GFS cycle %s: not complete yet (no %s.idx)" % (tag, run_url(run, max(hours))))
            continue
        try:
            m = build(run, hours, out, get=get, dec=dec)
            print("GFS cycle %s: wrote %d hours" % (tag, len(m["hours"])))
            return 0
        except Exception as e:          # a file vanished, came back broken, or isn't what we expect
            print("GFS cycle %s failed: %s" % (tag, e))
            for fn in os.listdir(out):
                if fn.startswith(PREFIX + "-" + tag) or fn == MANIFEST:
                    os.remove(os.path.join(out, fn))
    print("no complete GFS cycle in the last %d cycles" % CYCLES)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
