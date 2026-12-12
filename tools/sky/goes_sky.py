#!/usr/bin/env python3
"""Njord Weather - satellite sky over North America from GOES-19 (build 72).

Why (Aaran, 2026-12-09): automated airport stations see cloud only below
12,000 ft. Under a high deck they report CLR, and when NOAA's hourly sky
cover misses the deck too, Njord said "Mainly Clear" under a full overcast.
The satellite sees cloud tops at any height.

Run by .github/workflows/sky.yml every ~10 minutes. Takes the newest GOES-19
(GOES-East) ABI Level 2 Cloud Cover Layers file for the CONUS sector
(ABI-L2-CCLC, NOAA open data on AWS, public domain): 10 km at nadir, a new
scan every 5 minutes, on the satellite's own fixed grid (300 rows x 500
columns). Variables used:

  TCF        total cloud fraction 0..1
  CF1..CF5   cloud fraction (%) between surface-5,000 ft, 5,000-10,000,
             10,000-18,000, 18,000-24,000 and 24,000 ft-top (above sea level)
  DQF        0 good, 1 degraded, 2 bad

Writes into OUT_DIR:

  sky-SCAN.bin        cell-major, row-major over the fixed grid: for each
                      pixel BPC bytes:
                        0 total cloud % at the pixel
                        1 total cloud % over the 3x3 pixels around it (~30 km,
                          about the sky a person sees)
                        2..6 CF1..CF5 over the same 3x3
                        7 DQF at the pixel, + 128 when the total was estimated
                          from the layers (see below)
                        8 cloud thickness (optical depth x 5, 0..250 = 0..50) over
                          the same ~30 km: median of the cloudy 2-km pixels in each
                          10-km cell, then the 3x3 mean (build 72, Dec 12, shadow)
                      255 = no data

  Thickness (Aaran, 2026-12-12): the cloud fraction can't tell thin cirrus with the
  sun out (91%, Dec 10) from a thick grey high deck (100%, Dec 12). NOAA's Cloud
  Optical Depth (ABI-L2-CODC, same scan, 2 km) can: day values 0.5-50, night 1-8
  (GOES-16 COD ReadMe). Any trouble with that file -> byte 8 = 255, nothing else changes.

  TCF is often missing where the layers are not (first run, 2026-12-10 02:31 UTC,
  evening: TCF on 63% of pixels; Willmar had none but CF4 72%). There the total is
  the largest layer fraction - a floor, since layers can sit side by side.
  "Bad" pixels (DQF 2) - 2026-12-11 check: across CONUS ~90% of them are clear in
  NOAA's Clear Sky Mask (ABI-L2-ACMC, same scan, 2 km); Willmar's clear morning came
  through as DQF 2 with TCF 0, and the app threw it away. So for every DQF 2 pixel the
  job reads the mask's 5x5 2-km block: at most 20% cloudy -> that cloud % (layers 0),
  at least 80% cloudy -> that cloud % (layers kept), in between -> left as bad. A pixel
  set from the mask gets DQF 1 ("degraded"), which the app uses. No mask file -> as before.
  sky-manifest.json   scan, file, grid (x/y scale and offset in radians) and
                      the projection, so the relay can turn lat/lon into a pixel

The phone never downloads the .bin: Njord's relay answers /sky?lat=&lon= with
a 9-byte HTTP range read (it takes bytes_per_cell from the manifest).

usage: goes_sky.py OUT_DIR [--skip-scan YYYYMMDDHHMM]
Exit codes: 0 written, 3 nothing new, 1 failed.
"""
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.request

import numpy as np

BUCKET = "https://noaa-goes19.s3.amazonaws.com"
PRODUCT = "ABI-L2-CCLC"
COD_PRODUCT = "ABI-L2-CODC"         # Cloud Optical Depth, 2 km (build 72, Dec 12)
MASK_PRODUCT = "ABI-L2-ACMC"        # Clear Sky Mask: 0 clear, 1 probably clear, 2 probably cloudy, 3 cloudy
MISSING = 255
FIELDS = ["total", "total_area", "cf1", "cf2", "cf3", "cf4", "cf5", "dqf", "cod5"]
BPC = len(FIELDS)
LAYERS_FT = [[0, 5000], [5000, 10000], [10000, 18000], [18000, 24000], [24000, None]]


def list_keys(prefix, get=None):
    get = get or (lambda u: urllib.request.urlopen(u, timeout=60).read().decode())
    keys, token = [], None
    while True:
        u = f"{BUCKET}/?list-type=2&prefix={prefix}" + (f"&continuation-token={urllib.request.quote(token)}" if token else "")
        x = get(u)
        keys += re.findall(r"<Key>([^<]+)</Key>", x)
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", x)
        if not m:
            return keys
        token = m.group(1)


def scan_of(key):
    """OR_ABI-L2-CCLC-M6_G19_s20263440231173_... -> '202612100231' (scan start, UTC)."""
    m = re.search(r"_s(\d{4})(\d{3})(\d{2})(\d{2})", key)
    if not m:
        return None
    y, j, hh, mm = map(int, m.groups())
    t = dt.datetime(y, 1, 1) + dt.timedelta(days=j - 1, hours=hh, minutes=mm)
    return t.strftime("%Y%m%d%H%M")


def newest_key(now=None, get=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    for back in range(3):
        t = now - dt.timedelta(hours=back)
        keys = [k for k in list_keys(f"{PRODUCT}/{t:%Y}/{t:%j}/{t:%H}/", get) if k.endswith(".nc")]
        if keys:
            return sorted(keys, key=lambda k: scan_of(k) or "")[-1]
    return None


def mask_cloudy_share(acm, shape):
    """Clear Sky Mask (2 km, 5x the CCL grid) -> share of cloudy/probably cloudy
    2-km pixels in each 10-km cell, 0..1; NaN where fewer than 13 of the 25 are valid."""
    ny, nx = shape
    m = np.asarray(acm, dtype=np.float32)
    if m.shape[0] < ny * 5 or m.shape[1] < nx * 5:
        return None
    m = m[:ny * 5, :nx * 5].reshape(ny, 5, nx, 5)
    ok = (m >= 0) & (m <= 3)
    n = ok.sum(axis=(1, 3))
    cloudy = (ok & (m >= 2)).sum(axis=(1, 3))
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n >= 13, cloudy / np.maximum(n, 1), np.nan)


def fill_bad_from_mask(tcf, cf, dqf, share, lo=0.2, hi=0.8):
    """For DQF 2 pixels the mask is sure about (<= lo or >= hi cloudy): total from the
    mask, DQF 1. Clear ones get every layer 0. Returns new (tcf, cf, dqf, n_filled)."""
    if share is None:
        return tcf, cf, dqf, 0
    sure = (dqf == 2) & np.isfinite(share) & ((share <= lo) | (share >= hi))
    tcf, cf, dqf = tcf.copy(), cf.copy(), dqf.copy()
    tcf[sure] = share[sure]
    clear = sure & (share <= lo)
    cf[:, clear] = 0
    dqf[sure] = 1
    return tcf, cf, dqf, int(sure.sum())


def cod_cells(cod, shape):
    """2-km optical depth -> per 10-km cell: median of the valid (cloudy) 2-km pixels,
    NaN where fewer than 5 of the 25 have a value (mostly clear or no retrieval)."""
    ny, nx = shape
    a = np.asarray(cod, dtype=np.float32)
    if a.shape[0] < ny * 5 or a.shape[1] < nx * 5:
        return None
    a = a[:ny * 5, :nx * 5].reshape(ny, 5, nx, 5).transpose(0, 2, 1, 3).reshape(ny, nx, 25)
    a = np.where(np.isfinite(a) & (a > 0), a, np.nan)
    n = np.isfinite(a).sum(axis=2)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(a, axis=2)
    return np.where(n >= 5, med, np.nan)


def cod_byte(cells):
    """per-cell optical depth (NaN missing) -> 3x3 mean x 5 as uint8, 255 missing."""
    out = np.full(cells.shape, MISSING, dtype=np.uint8)
    m = area_mean(cells)
    ok = np.isfinite(m)
    out[ok] = np.clip(np.rint(m[ok] * 5), 0, 250).astype(np.uint8)
    return out


def read_cod(path):
    import netCDF4
    with netCDF4.Dataset(path) as d:
        d.set_auto_maskandscale(True)
        return np.ma.filled(d.variables["COD"][:].astype(np.float32), np.nan)


def read_mask(path):
    import netCDF4
    with netCDF4.Dataset(path) as d:
        d.set_auto_maskandscale(False)
        return np.asarray(d.variables["ACM"][:])


def area_mean(a):
    """3x3 mean of a (ny, nx) float array with NaN for no data; NaN only where
    the whole 3x3 is missing."""
    ny, nx = a.shape
    p = np.pad(a, 1, constant_values=np.nan)
    stack = np.stack([p[dy:dy + ny, dx:dx + nx] for dy in range(3) for dx in range(3)])
    ok = np.isfinite(stack)
    n = ok.sum(axis=0)
    s = np.where(ok, stack, 0).sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, s / np.maximum(n, 1), np.nan)


def to_byte(a):
    """0..100 float with NaN -> uint8 with 255 for no data."""
    out = np.full(a.shape, MISSING, dtype=np.uint8)
    ok = np.isfinite(a)
    out[ok] = np.clip(np.rint(a[ok]), 0, 100).astype(np.uint8)
    return out


def pack(tcf, cf, dqf, cod=None):
    """tcf: (ny,nx) 0..1 float (NaN missing); cf: (5,ny,nx) 0..100 float (NaN
    missing); dqf: (ny,nx) int with 255 missing -> cell-major bytes."""
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            layer_max = np.nanmax(cf, axis=0)              # NaN where every layer is missing
    est = ~np.isfinite(tcf) & np.isfinite(layer_max)
    total = np.where(np.isfinite(tcf), tcf * 100, layer_max)
    planes = [to_byte(total), to_byte(area_mean(total))]
    planes += [to_byte(area_mean(cf[i])) for i in range(5)]
    q = np.where((dqf >= 0) & (dqf <= 2), dqf, MISSING).astype(np.int16)
    q = np.where((q != MISSING) & est, q + 128, q)
    planes.append(q.astype(np.uint8))
    planes.append(cod if cod is not None else np.full(tcf.shape, MISSING, dtype=np.uint8))
    return np.ascontiguousarray(np.stack(planes, axis=-1)).tobytes()


def latlon_to_xy(lat, lon, p):
    """GOES-R fixed-grid projection (PUG Vol. 3, section 4.2.8): lat/lon in
    degrees -> scan angles (x, y) in radians, or None when the point can't be
    seen from the satellite. Same math as the relay (worker.js skyPixel)."""
    req, rpol, H = p["r_eq"], p["r_pol"], p["h"] + p["r_eq"]
    e2 = 1 - (rpol * rpol) / (req * req)
    phi, lam = math.radians(lat), math.radians(lon - p["lon_0"])
    phic = math.atan((rpol * rpol) / (req * req) * math.tan(phi))
    rc = rpol / math.sqrt(1 - e2 * math.cos(phic) ** 2)
    sx = H - rc * math.cos(phic) * math.cos(lam)
    sy = -rc * math.cos(phic) * math.sin(lam)
    sz = rc * math.sin(phic)
    if H * (H - sx) < sy * sy + (req * req) / (rpol * rpol) * sz * sz:
        return None
    x = math.asin(-sy / math.sqrt(sx * sx + sy * sy + sz * sz))
    y = math.atan(sz / sx)
    return x, y


def latlon_to_rc(lat, lon, m):
    """lat/lon -> (row, col) in the manifest's grid, or None outside it."""
    xy = latlon_to_xy(lat, lon, m["proj"])
    if xy is None:
        return None
    x, y = xy
    c = round((x - m["x_offset"]) / m["x_scale"])
    r = round((y - m["y_offset"]) / m["y_scale"])
    if 0 <= r < m["ny"] and 0 <= c < m["nx"]:
        return r, c
    return None


def read_file(path):
    import netCDF4
    with netCDF4.Dataset(path) as d:
        d.set_auto_maskandscale(True)
        tcf = np.ma.filled(d.variables["TCF"][:].astype(np.float32), np.nan)
        cf = np.stack([np.ma.filled(d.variables[f"CF{i}"][:].astype(np.float32), np.nan) for i in range(1, 6)])
        dqf = np.ma.filled(d.variables["DQF"][:].astype(np.int16), MISSING)
        x_raw, y_raw = d.variables["x"][:], d.variables["y"][:]
        pr = d.variables["goes_imager_projection"]
        proj = {"h": float(pr.perspective_point_height), "r_eq": float(pr.semi_major_axis),
                "r_pol": float(pr.semi_minor_axis), "lon_0": float(pr.longitude_of_projection_origin)}
        # x/y as stored: value = raw*scale + offset; netCDF4 already applied it to x_raw/y_raw,
        # so take the spacing and the first value from the decoded coordinates
        xs = np.asarray(x_raw, dtype=np.float64)
        ys = np.asarray(y_raw, dtype=np.float64)
        grid = {"x_offset": float(xs[0]), "x_scale": float((xs[-1] - xs[0]) / (len(xs) - 1)),
                "y_offset": float(ys[0]), "y_scale": float((ys[-1] - ys[0]) / (len(ys) - 1))}
        start = d.getncattr("time_coverage_start")
        end = d.getncattr("time_coverage_end")
    return tcf, cf, dqf, proj, grid, start, end


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    out = argv[1]
    skip = argv[argv.index("--skip-scan") + 1] if "--skip-scan" in argv else None
    os.makedirs(out, exist_ok=True)
    key = newest_key()
    if not key:
        print("no GOES-19 CCLC file in the last 3 hours")
        return 1
    scan = scan_of(key)
    print("newest:", key, "scan", scan)
    if skip and scan == skip:
        print("already published")
        return 3
    tmp = os.path.join(out, "_in.nc")
    urllib.request.urlretrieve(f"{BUCKET}/{key}", tmp)
    tcf, cf, dqf, proj, grid, start, end = read_file(tmp)
    os.remove(tmp)
    ny, nx = tcf.shape
    # the Clear Sky Mask for the same scan (same start minute); any trouble -> skip it
    try:
        m = re.search(r"_s(\d{11})", key).group(1)
        t = dt.datetime.strptime(scan, "%Y%m%d%H%M")
        mk = [k for k in list_keys(f"{MASK_PRODUCT}/{t:%Y}/{t:%j}/{t:%H}/") if f"_s{m}" in k and k.endswith(".nc")]
        if mk:
            urllib.request.urlretrieve(f"{BUCKET}/{mk[0]}", tmp)
            share = mask_cloudy_share(read_mask(tmp), (ny, nx))
            os.remove(tmp)
            tcf, cf, dqf, n = fill_bad_from_mask(tcf, cf, dqf, share)
            print(f"clear sky mask: {mk[0].split('/')[-1]} - {n} bad pixels set from it")
        else:
            print("clear sky mask: no file for this scan yet")
    except Exception as e:
        print("clear sky mask skipped:", e)
    # cloud thickness for the same scan; any trouble -> no thickness, the rest as before
    cod = None
    try:
        m = re.search(r"_s(\d{11})", key).group(1)
        t = dt.datetime.strptime(scan, "%Y%m%d%H%M")
        ck = [k for k in list_keys(f"{COD_PRODUCT}/{t:%Y}/{t:%j}/{t:%H}/") if f"_s{m}" in k and k.endswith(".nc")]
        if ck:
            urllib.request.urlretrieve(f"{BUCKET}/{ck[0]}", tmp)
            cells = cod_cells(read_cod(tmp), (ny, nx))
            os.remove(tmp)
            if cells is not None:
                cod = cod_byte(cells)
                print(f"cloud thickness: {ck[0].split('/')[-1]} - value on {np.isfinite(cells).mean() * 100:.0f}% of cells")
            else:
                print("cloud thickness: grid size didn't match - skipped")
        else:
            print("cloud thickness: no file for this scan yet")
    except Exception as e:
        print("cloud thickness skipped:", e)
    fname = f"sky-{scan}.bin"
    with open(os.path.join(out, fname), "wb") as f:
        f.write(pack(tcf, cf, dqf, cod))
    man = {"scan": start, "scan_end": end, "file": fname, "ny": ny, "nx": nx, "bytes_per_cell": BPC,
           "fields": FIELDS, "missing": MISSING, "layers_ft_msl": LAYERS_FT, **grid, "proj": proj,
           "source": key, "satellite": "GOES-19 (GOES-East)", "product": "ABI L2 Cloud Cover Layers, CONUS",
           "credit": "NOAA GOES-19"}
    with open(os.path.join(out, "sky-manifest.json"), "w") as f:
        json.dump(man, f)
    valid = np.isfinite(tcf).mean() * 100
    anyl = np.isfinite(cf).any(axis=0).mean() * 100
    print(f"wrote {fname}: {ny}x{nx}, TCF on {valid:.0f}% of pixels, layers on {anyl:.0f}%")
    for name, (la, lo) in {"Willmar MN": (45.12, -95.04), "Denver": (39.74, -104.99), "Miami": (25.76, -80.19),
                           "Seattle": (47.61, -122.33), "Tromso (outside)": (69.65, 18.96)}.items():
        rc = latlon_to_rc(la, lo, man)
        if rc is None:
            print(f"  {name}: outside")
            continue
        r, c = rc
        v = [tcf[r, c] * 100] + [cf[i, r, c] for i in range(5)]
        th = None if cod is None or cod[r, c] == MISSING else cod[r, c] / 5
        print(f"  {name}: pixel {r},{c} TCF {v[0]:.0f}% layers {[None if not np.isfinite(x) else int(x) for x in v[1:]]} dqf {dqf[r, c]} thickness {th}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
