#!/usr/bin/env python3
"""Offline checks for hrrr_wind.py (build 64) - no network, no pygrib.

Builds an HRRR-shaped Lambert conformal grid (same projection, 9 km instead
of 3 km to keep it quick), puts a known wind on it in HRRR's grid-relative
form (worked out independently, by projecting small steps east and north),
and runs the job end to end through a fake bucket. Checks: .idx parsing,
skipping an incomplete run, the grid->earth rotation, the 0.25 degree
binning, the PNG bytes and the manifest.
  python3 tools/wind/test_hrrr_wind.py
"""
import datetime as dt
import json
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr_wind as H  # noqa: E402

R = 6371229.0
LAT1, LON1, LOV, LATIN = 21.138123, -122.719528, -97.5, 38.5
N = np.sin(np.radians(LATIN))
F = np.cos(np.radians(LATIN)) * np.tan(np.pi / 4 + np.radians(LATIN) / 2) ** N / N


def fwd(lat, lon):
    rho = R * F / np.tan(np.pi / 4 + np.radians(lat) / 2) ** N
    th = N * np.radians(lon - LOV)
    return rho * np.sin(th), -rho * np.cos(th)


def inv(x, y):
    rho = np.hypot(x, y)
    th = np.arctan2(x, -y)
    lon = LOV + np.degrees(th / N)
    lat = np.degrees(2 * np.arctan((R * F / rho) ** (1 / N)) - np.pi / 2)
    return lat, lon


def hrrr_grid(step=9000.0):
    x0, y0 = fwd(LAT1, LON1)
    nx, ny = int(1799 * 3000 / step), int(1059 * 3000 / step)
    X, Y = np.meshgrid(x0 + np.arange(nx) * step, y0 + np.arange(ny) * step)
    return inv(X, Y)


def true_wind(lat, lon):
    """a field with structure: a westerly jet in the north, a cyclone over Kansas"""
    u = 12.0 * np.exp(-((lat - 45) / 4.0) ** 2)
    v = np.zeros_like(lat)
    cy, cx = 38.5, -98.0
    dy, dx = lat - cy, (lon - cx) * np.cos(np.radians(lat))
    r2 = dx * dx + dy * dy
    k = 15.0 * np.exp(-r2 / 18.0)
    return u - k * dy / 3.0, v + k * dx / 3.0


def grid_relative(u, v, lat, lon):
    """earth wind -> grid components, from how the projection maps tiny steps
    east and north (independent of the job's rotation formula)"""
    e = 1e-4
    x, y = fwd(lat, lon)
    xe, ye = fwd(lat, lon + e)
    xn, yn = fwd(lat + e, lon)
    ex, ey = xe - x, ye - y
    nx_, ny_ = xn - x, yn - y
    le, ln = np.hypot(ex, ey), np.hypot(nx_, ny_)
    ex, ey, nx_, ny_ = ex / le, ey / le, nx_ / ln, ny_ / ln
    return u * ex + v * nx_, u * ey + v * ny_


def check(cond, label):
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        check.fail += 1


check.fail = 0


def png_rgba(b):
    """minimal PNG reader for what H.png writes (RGBA8, filter 0)"""
    assert b[:8] == b"\x89PNG\r\n\x1a\n"
    p, idat, w, h = 8, b"", 0, 0
    while p < len(b):
        n = int.from_bytes(b[p:p + 4], "big"); t = b[p + 4:p + 8]; d = b[p + 8:p + 8 + n]; p += 12 + n
        if t == b"IHDR":
            w, h = int.from_bytes(d[:4], "big"), int.from_bytes(d[4:8], "big")
        elif t == b"IDAT":
            idat += d
    raw = zlib.decompress(idat)
    rows = [raw[y * (w * 4 + 1) + 1:(y + 1) * (w * 4 + 1)] for y in range(h)]
    return np.frombuffer(b"".join(rows), dtype=np.uint8).reshape(h, w, 4)


def main():
    # .idx parsing
    idx = ("70:40000000:d=2026120112:TMP:2 m above ground:anl:\n"
           "71:41000000:d=2026120112:UGRD:10 m above ground:anl:\n"
           "72:42000500:d=2026120112:VGRD:10 m above ground:anl:\n"
           "73:43001000:d=2026120112:WIND:10 m above ground:anl:\n")
    check(H.idx_ranges(idx) == [[41000000, 42000499], [42000500, 43000999]], "idx: byte ranges of 10 m U and V")
    check(H.idx_ranges(idx.split("73:")[0]) [1] == [42000500, None], "idx: last field runs to the end of the file")

    lat, lon = hrrr_grid()
    ue, ve = true_wind(lat, lon)
    ug, vg = grid_relative(ue, ve, lat, lon)

    # rotation alone, against the independent projection
    ur, vr = H.to_earth(ug, vg, lon, LOV % 360, LATIN)
    err = np.max(np.hypot(ur - ue, vr - ve))
    check(err < 0.01, "grid->earth rotation matches the projection (max error %.4f m/s)" % err)

    # end to end through a fake bucket; the newest run has no f18 yet
    now = dt.datetime(2026, 12, 1, 15, 20, tzinfo=dt.timezone.utc)
    runs = H.candidate_runs(now)
    check(runs[0].hour == 14 and len(runs) == H.LOOKBACK, "runs: newest first, from the hour before")
    have = {runs[1]}                                      # 13Z complete, 14Z still coming
    head = lambda u: any(r.strftime("hrrr.%Y%m%d/conus/hrrr.t%Hz") in u for r in have)
    check(not H.complete(runs[0], H.HOURS, head) and H.complete(runs[1], H.HOURS, head), "incomplete run skipped")

    fidx = ("1:0:d=x:UGRD:10 m above ground:anl:\n2:32:d=x:VGRD:10 m above ground:anl:\n"
            "3:64:d=x:MSLMA:mean sea level:anl:\n4:96:d=x:TMP:2 m above ground:anl:\n").encode()
    calls = []

    def get(url, rng=None, **k):
        calls.append((url, rng))
        if url.endswith(".idx"):
            return fidx
        return b"GRIB" + b"\0" * (rng[1] - rng[0] - 3)

    # a 990 hPa low over Kansas in 1020 hPa surroundings
    def true_p(la, lo):
        return 1020.0 - 30.0 * np.exp(-((la - 38.5) ** 2 + ((lo + 98.0) * 0.8) ** 2) / 40.0)
    pt = true_p(lat, lon)

    def dec(g, tmp):
        check.calls = getattr(check, "calls", 0) + 1
        return ug, vg, lat, lon, LOV % 360, LATIN, True, pt

    out = tempfile.mkdtemp()
    m = H.build(runs[1], H.HOURS, out, get=get, dec=dec)
    check(all(c[1] is not None for c in calls if not c[0].endswith(".idx")), "only range requests for GRIB data")
    check(len(m["hours"]) == 7 and m["hours"][0]["file"] == "wind-2026120113-f00.png" and m["run"] == "2026-12-01T13:00Z",
          "manifest: 7 hours, run-keyed names")
    check(m["hours"][-1]["valid"] == "2026-12-02T07:00Z", "manifest: valid times")
    mj = json.load(open(os.path.join(out, "manifest.json")))
    check(mj["grid"]["nx"] == 237 and mj["grid"]["ny"] == 105 and mj["scale"] == 40, "manifest: grid 237 x 105, scale 40")

    raw = open(os.path.join(out, m["hours"][0]["file"]), "rb").read()
    px = png_rgba(raw)
    check(px.shape == (105, 237, 4) and (px[..., 3] == 255).all(), "png: 237 x 105, opaque")
    mask = px[..., 2] > 0
    du = (px[..., 0].astype(float) - 127.5) / 127.5 * 40
    dv = (px[..., 1].astype(float) - 127.5) / 127.5 * 40
    glat = H.NORTH - np.arange(H.NY)[:, None] * H.STEP + 0 * np.arange(H.NX)[None, :]
    glon = H.WEST + np.arange(H.NX)[None, :] * H.STEP + 0 * glat
    tu, tv = true_wind(glat, glon)
    e = np.hypot(du - tu, dv - tv)[mask]
    check(mask.mean() > 0.9, "png: HRRR covers %.0f%% of the box" % (100 * mask.mean()))
    check(np.percentile(e, 95) < 0.6, "png: decoded winds match the true field (95%% within %.2f m/s, max %.2f)"
          % (np.percentile(e, 95), e.max()))
    # spot: Kansas cyclone is counter-clockwise (south wind east of the centre)
    j, i = int(round((50 - 38.5) / .25)), int(round((-95.0 + 125) / .25))
    check(dv[j, i] > 5, "png: south wind east of the low (%.1f m/s)" % dv[j, i])
    pp = 950.0 + (px[..., 2].astype(float) - 1) * 0.5
    pe = np.abs(pp - true_p(glat, glon))[mask]
    check("pres" in mj and np.percentile(pe, 95) < 0.6, "png: pressure decodes (95%% within %.2f hPa)" % np.percentile(pe, 95))
    check(abs(pp[int(round((50 - 38.5) / .25)), int(round((-98.0 + 125) / .25))] - 990) < 1.5, "png: the low's centre near 990 hPa")
    check(sum(1 for c in calls if c[1] is not None) == 3 * 7, "three range requests per hour (U, V, pressure)")
    print("sizes:", ", ".join("%d B" % os.path.getsize(os.path.join(out, h["file"])) for h in m["hours"][:2]), "...")
    if len(sys.argv) > 1:                       # keep the files for the app's screenshot
        import shutil
        shutil.copytree(out, sys.argv[1], dirs_exist_ok=True)
        print("copied to", sys.argv[1])
    if check.fail:
        print(check.fail, "failed"); sys.exit(1)
    print("all wind job checks passed")


if __name__ == "__main__":
    main()
