#!/usr/bin/env python3
"""Njord Weather - forecast radar from NOAA HRRR (build 64).

Run hourly by .github/workflows/wind.yml, next to hrrr_wind.py and from the
same NOAA bucket. Takes the newest complete HRRR CONUS run's composite
reflectivity (REFC: what the model expects radar to show, the strongest echo
in each column) for every hour f01..f18 - one GRIB message per hour fetched
with an HTTP range request, ~1-2 MB each - and lays it on a 0.05 degree
lat/lon grid over the lower 48 (the strongest 3 km point in each cell, so
storm cores keep their colour). Writes, into the output folder:

  rad-YYYYMMDDHH-fFF.png   one per forecast hour, 8-bit RGBA:
                           R = dBZ * 3 (0 = nothing, below 5 dBZ), so 0..85 dBZ;
                           G = 0; B = 255 inside HRRR's domain, 0 outside;
                           A = 255. Row 0 is the north edge, column 0 the west edge.
  radar-manifest.json      grid, run time and the hour files.

This is a model forecast, not a radar scan: the app labels it "Forecast".

usage: hrrr_radar.py OUT_DIR [--skip-run YYYYMMDDHH] [--hours 1,2,...]
Exit codes: 0 written, 3 nothing new, 1 no complete run could be fetched.
Needs numpy and pygrib.
"""
import datetime as dt
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr_wind as H  # noqa: E402  (HTTP, .idx, run choice and PNG writing are shared)

HOURS = list(range(1, 19))
WEST, EAST, SOUTH, NORTH, STEP = -125.0, -66.0, 24.0, 50.0, 0.05
NX = int(round((EAST - WEST) / STEP)) + 1   # 1181
NY = int(round((NORTH - SOUTH) / STEP)) + 1 # 521
FIELD = "REFC:entire atmosphere"
DBZ_MIN, DBZ_K = 5.0, 3.0                   # below 5 dBZ is nothing; byte = dBZ * 3


def fetch_refc(run, f, get=H.http):
    idx = get(H.run_url(run, f) + ".idx")
    if idx is None:
        raise RuntimeError("no idx for f%02d" % f)
    rng = H.idx_ranges(idx.decode("utf-8", "replace"), (FIELD,))[0]
    b = get(H.run_url(run, f), rng=rng)
    if not b or b[:4] != b"GRIB":
        raise RuntimeError("bad GRIB range for f%02d" % f)
    return b


def decode(grib_bytes, tmp):
    """(dbz, lats, lons)"""
    import pygrib
    with open(tmp, "wb") as fh:
        fh.write(grib_bytes)
    g = pygrib.open(tmp)
    m = g.message(1)
    lats, lons = m.latlons()
    vals = m.values
    g.close()
    a = np.ma.filled(np.ma.asarray(vals, dtype=np.float64), np.nan)
    return a, lats, lons


class MaxBinner:
    """the strongest 3 km point in each 0.05 degree cell; a cell with no
    point in it (a few, where the 3 km grid and the 0.05 degree grid beat)
    takes the strongest of its neighbours inside the domain"""
    def __init__(self, lats, lons):
        lo = ((lons + 180.0) % 360.0) - 180.0
        i = np.rint((lo - WEST) / STEP).astype(np.int64)
        j = np.rint((NORTH - lats) / STEP).astype(np.int64)
        ok = (i >= 0) & (i < NX) & (j >= 0) & (j < NY)
        self.ok = ok.ravel()
        self.cell = (j * NX + i).ravel()[self.ok]
        n = np.bincount(self.cell, minlength=NX * NY).reshape(NY, NX)
        has = n > 0
        # the domain: cells with points, plus single-cell gaps between them
        near = np.zeros_like(has)
        for dj in (-1, 0, 1):
            for di in (-1, 0, 1):
                near |= np.roll(np.roll(has, dj, 0), di, 1)
        self.has, self.mask = has, has | (near & self._inside(has))

    @staticmethod
    def _inside(has):
        """cells with data both to the left and right in their row (keeps the
        gap filling from growing the domain's outer edge)"""
        l = np.maximum.accumulate(has, axis=1)
        r = np.maximum.accumulate(has[:, ::-1], axis=1)[:, ::-1]
        return l & r

    def max(self, a):
        v = np.asarray(a, dtype=np.float64).ravel()[self.ok]
        v = np.where(np.isfinite(v), v, -99.0)
        out = np.full(NX * NY, -99.0)
        np.maximum.at(out, self.cell, v)
        out = out.reshape(NY, NX)
        gap = self.mask & ~self.has
        if gap.any():
            fill = np.full_like(out, -99.0)
            for dj in (-1, 0, 1):
                for di in (-1, 0, 1):
                    sh = np.roll(np.roll(np.where(self.has, out, -99.0), dj, 0), di, 1)
                    fill = np.maximum(fill, sh)
            out = np.where(gap, fill, out)
        return out


def encode(dbz, mask):
    rgba = np.zeros((NY, NX, 4), dtype=np.uint8)
    d = np.where(mask & (dbz >= DBZ_MIN), dbz, 0.0)
    rgba[..., 0] = np.clip(np.rint(d * DBZ_K), 0, 255).astype(np.uint8)
    rgba[..., 2] = np.where(mask, 255, 0)
    rgba[..., 3] = 255
    return rgba


def name(run, f):
    return "rad-%s-f%02d.png" % (run.strftime("%Y%m%d%H"), f)


def manifest(run, hours):
    return {
        "v": 1, "source": "NOAA HRRR", "kind": "forecast radar (simulated composite reflectivity)",
        "run": H.iso(run), "made": H.iso(dt.datetime.now(dt.timezone.utc)),
        "grid": {"west": WEST, "north": NORTH, "east": EAST, "south": SOUTH, "step": STEP, "nx": NX, "ny": NY},
        "dbz": {"k": DBZ_K, "min": DBZ_MIN},
        "encoding": "R = dBZ * k (0 = nothing); B = 255 inside the model's domain, 0 outside; row 0 = north",
        "hours": [{"f": f, "valid": H.iso(run + dt.timedelta(hours=f)), "file": name(run, f)} for f in hours],
    }


def build(run, hours, out, get=H.http, dec=decode):
    binner, tmp = None, os.path.join(out, ".tmp-radar.grib2")
    for f in hours:
        t0 = time.time()
        g = fetch_refc(run, f, get)
        dbz, lats, lons = dec(g, tmp)
        if binner is None:
            binner = MaxBinner(lats, lons)
        data = H.png(encode(binner.max(dbz), binner.mask))
        with open(os.path.join(out, name(run, f)), "wb") as fh:
            fh.write(data)
        print("radar f%02d: %d KB GRIB -> %d KB PNG in %.1f s" % (f, len(g) // 1024, len(data) // 1024, time.time() - t0))
    if os.path.exists(tmp):
        os.remove(tmp)
    m = manifest(run, hours)
    with open(os.path.join(out, "radar-manifest.json"), "w") as fh:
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
    for run in H.candidate_runs(now):
        tag = run.strftime("%Y%m%d%H")
        if not H.complete(run, hours):
            print("run %s: not complete yet" % tag)
            continue
        if tag == skip:
            print("run %s is already published - nothing new" % tag)
            return 3
        try:
            m = build(run, hours, out)
            print("run %s: wrote %d radar hours" % (tag, len(m["hours"])))
            return 0
        except Exception as e:
            print("run %s failed: %s" % (tag, e))
            for fn in os.listdir(out):
                if fn.startswith("rad-" + tag) or fn == "radar-manifest.json":
                    os.remove(os.path.join(out, fn))
    print("no complete HRRR run in the last %d hours" % H.LOOKBACK)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
