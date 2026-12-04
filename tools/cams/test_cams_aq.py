#!/usr/bin/env python3
"""Self-test for cams_aq.py (run by the workflow before every fetch)."""
import os, sys, struct, zlib
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cams_aq as C

def eq(a, b, what):
    if a != b: sys.exit("FAIL %s: %r != %r" % (what, a, b))

# US AQI against EPA's own breakpoints (PM2.5 as revised 2024)
a, d = C.us_aqi([9.0], [0], [0], [0]); eq(int(a[0]), 50, "PM2.5 9.0 -> 50")
a, d = C.us_aqi([35.4], [0], [0], [0]); eq(int(a[0]), 100, "PM2.5 35.4 -> 100")
a, d = C.us_aqi([12.0], [0], [0], [0]); eq(int(a[0]), 56, "PM2.5 12.0 -> 56 (EPA formula)")
a, d = C.us_aqi([55.5], [0], [0], [0]); eq(int(a[0]), 151, "PM2.5 55.5 -> 151")
a, d = C.us_aqi([1000], [0], [0], [0]); eq(int(a[0]), 500, "off the scale -> 500")
a, d = C.us_aqi([2], [160], [0], [0]); eq((int(a[0]), int(d[0])), (103, 1), "PM10 160 -> 103, main PM10")
a, d = C.us_aqi([2], [0], [60 * 1.96], [0]); eq((int(a[0]), int(d[0])), (67, 2), "ozone 60 ppb -> 67, main ozone")
a, d = C.us_aqi([np.nan], [np.nan], [np.nan], [np.nan]); eq(bool(np.isnan(a[0])), True, "no data stays no data")
eq(int(C.pack_aqi(np.array([103.0]), np.array([1]))[0]), 103 | (1 << 9), "packing")
eq(int(C.pack_aqi(np.array([np.nan]), np.array([0]))[0]), 0xFFFF, "no data packs to 0xFFFF")

# pollen (US National Allergy Bureau scale)
eq(C.pollen_level(np.array([0, 3, 25, 500]), "grass").tolist(), [0, 1, 3, 4], "grass levels")
eq(C.pollen_level(np.array([14, 15, 89, 90]), "tree").tolist(), [1, 2, 2, 3], "tree levels")
eq(int(C.pollen_level(np.array([np.nan]), "weed")[0]), 15, "pollen no data")
p = C.pack_pollen([np.array([v], dtype=np.uint8) for v in (1, 2, 3, 4, 0, 15)])
eq(p[0].tolist(), [0x21, 0x43, 0xF0], "pollen nibbles")

# cell-major layout: cell (r, c) starts at (r*nx + c) * T * k
T, ny, nx, k = 3, 2, 4, 2
x = np.arange(T * ny * nx * k, dtype=np.uint8).reshape(T, ny, nx, k)
b = C.cell_major(x)
r, c = 1, 2
off = (r * nx + c) * T * k
eq(list(b[off:off + T * k]), [int(v) for v in x[:, r, c, :].ravel()], "cell bytes")

# map: rows north to south inside the picture's latitude range, NaN = see-through
w, h = C.map_size()
la = C.merc_rows(h)
eq(bool(la[0] < C.MAP_N and la[-1] > C.MAP_S and np.all(np.diff(la) < 0)), True, "map rows")
grid = {"west": -180.0, "north": 90.0, "step": 0.4, "nx": 900, "ny": 451}
f = np.full((451, 900), np.nan); f[100, 450] = 120
s = C.sample(grid, f, np.array([50.0]), np.array([0.0]))
eq(float(s[0, 0]), 120.0, "nearest-cell sample")
rgba = C.aqi_rgba(np.array([[np.nan, 20, 120]]))
eq(rgba[0, 0, 3], 0, "no data is see-through"); eq(rgba[0, 1, 3], 0, "Good is see-through")
eq(tuple(rgba[0, 2, :3]), (255, 126, 0), "120 is orange")
# Europe fades into the world grid at its edge (no visible box)
eg = {"west": -25.0, "north": 72.0, "step": 0.1, "nx": 701, "ny": 421}
la = np.array([50.0]); lo = np.array([-25.0, -24.0, -20.0, 0.0, 50.0])
bl = C.blend_europe(np.full((1, 5), 100.0), np.array([[40.0, 40.0, 40.0, 40.0, np.nan]]), la, lo, eg)
eq([round(float(x)) for x in bl[0]], [100, 80, 40, 40, 100], "blend at Europe's west edge")
# land mask: Brussels on land, mid-Atlantic not
try:
    lm = C.land_mask(w, h, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "land.json"))
    def px(la_, lo_):
        y0, y1 = C.merc_y(C.MAP_N), C.merc_y(C.MAP_S)
        return lm[int((C.merc_y(la_) - y0) / (y1 - y0) * h), int((lo_ + 180) / 360 * w)]
    eq((bool(px(50.85, 4.35)), bool(px(45.12, -95.04)), bool(px(35.0, -40.0))), (True, True, False), "land mask")
except ImportError:
    print("(Pillow not installed: land mask not tested)")
png = C.png(rgba)
eq(png[:8], b"\x89PNG\r\n\x1a\n", "png header")

# reading: lon 0..360 and lat south-first come out west-first, north-first
try:
    import xarray as xr
    ds = xr.Dataset({"v": (("time", "latitude", "longitude"), np.arange(2 * 3 * 4, dtype=np.float32).reshape(2, 3, 4))},
                    coords={"latitude": [10.0, 10.4, 10.8], "longitude": [0.0, 90.0, 180.0, 270.0]})
    v, g = C.to_grid(ds, "v")
    eq((g["west"], g["north"], g["nx"], g["ny"]), (-180.0, 10.8, 4, 3), "grid after reorder")
    eq(float(v[0, 0, 0]), float(ds["v"].values[0, 2, 2]), "north-west cell is lat 10.8, lon 180 -> -180")
except ImportError:
    print("(xarray not installed: reader not tested)")
print("cams_aq self-test OK")
