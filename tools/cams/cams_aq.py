#!/usr/bin/env python3
"""Njord Weather - air quality and pollen from Copernicus CAMS (build 67).

Run daily by .github/workflows/cams.yml. Takes the newest 00 UTC CAMS
forecasts from the Copernicus Atmosphere Data Store (ADS_KEY):

  Europe  cams-europe-air-quality-forecasts (ensemble, 0.1 deg, to 96 h):
          PM2.5, PM10, ozone, NO2 and six pollens (alder, birch, grass,
          mugwort, olive, ragweed)
  World   cams-global-atmospheric-composition-forecasts (0.4 deg, to 96 h):
          PM2.5, PM10, and ozone + NO2 on the lowest model level (137)

every 3 hours, and writes into OUT_DIR:

  aqw-RUN.bin   world, cell-major: for each cell (row 0 = north, col 0 = west,
                lon -180..180) its T steps as uint16 little-endian:
                bits 0-8 = US AQI (0..500, estimated), bits 9-10 = main
                pollutant (0 PM2.5, 1 PM10, 2 ozone, 3 NO2), 0xFFFF = no data.
  aqe-RUN.bin   Europe, same layout, 5 bytes a step: the uint16 above, then
                three bytes of pollen levels, one nibble per type in POLLEN
                order (low nibble first): 0 none, 1 low, 2 moderate, 3 high,
                4 very high, 15 no data.
  aqm-RUN-fFF.png   map picture of the estimated AQI (world + Europe blended,
                    Web Mercator, EPA colours, see-through), one per step
  pol-RUN-fFF.png   map picture of the highest pollen level (Europe)
  aq-manifest.json  run, steps, grids, byte layout and the files

The phone never downloads the .bin files: Njord's Cloudflare relay answers
/aq?lat=&lon= by reading one cell's bytes with an HTTP range request.

Estimates, labelled as such in the app: CAMS is a model, hourly values stand
in for EPA's 24-hour (particles) and 8-hour (ozone) averages, and the world
ozone/NO2 mixing ratios are turned into ug/m3 with a standard air density.

Licence: Copernicus licence (free, commercial use allowed); credit
"Generated using Copernicus Atmosphere Monitoring Service information".

usage: cams_aq.py OUT_DIR [--skip-run YYYYMMDD] [--day YYYY-MM-DD]
Exit codes: 0 written, 3 nothing new, 1 failed.
"""
import datetime as dt
import glob
import json
import math
import os
import struct
import sys
import zipfile
import zlib

import numpy as np

STEPS = list(range(0, 97, 3))
POLLEN = ["alder", "birch", "grass", "mugwort", "olive", "ragweed"]
EU_VARS = {"pm2p5": "particulate_matter_2.5um", "pm10": "particulate_matter_10um",
           "o3": "ozone", "no2": "nitrogen_dioxide",
           **{p: p + "_pollen" for p in POLLEN}}

# ---- US AQI (EPA; PM2.5 table as revised May 2024) ---------------------------
# (concentration low, high, AQI low, high); the last row runs to AQI 500
PM25 = [(0.0, 9.0, 0, 50), (9.1, 35.4, 51, 100), (35.5, 55.4, 101, 150), (55.5, 125.4, 151, 200),
        (125.5, 225.4, 201, 300), (225.5, 325.4, 301, 500)]
PM10 = [(0, 54, 0, 50), (55, 154, 51, 100), (155, 254, 101, 150), (255, 354, 151, 200),
        (355, 424, 201, 300), (425, 604, 301, 500)]
O3_PPB = [(0, 54, 0, 50), (55, 70, 51, 100), (71, 85, 101, 150), (86, 105, 151, 200), (106, 200, 201, 300)]
NO2_PPB = [(0, 53, 0, 50), (54, 100, 51, 100), (101, 360, 101, 150), (361, 649, 151, 200),
           (650, 1249, 201, 300), (1250, 2049, 301, 500)]
UGM3_PER_PPB = {"o3": 1.96, "no2": 1.88}        # at 25 C, 1 atm
AIR_DENSITY = 1.2                               # kg/m3, for world mixing ratios


def sub_index(c, table):
    """EPA's piecewise-linear index; gaps between rows (9.0..9.1) are joined"""
    c = np.asarray(c, dtype=np.float64)
    xs, ys = [], []
    for lo, hi, ilo, ihi in table:
        xs += [lo, hi]; ys += [ilo, ihi]
    out = np.interp(c, xs, ys)
    out = np.where(c > xs[-1], ys[-1], out)       # off the scale: 500 (or 300 for ozone)
    return np.where(np.isfinite(c), out, np.nan)


def us_aqi(pm25, pm10, o3, no2):
    """(aqi 0..500 rounded, main pollutant 0..3), NaN-safe; inputs in ug/m3"""
    subs = np.stack([sub_index(pm25, PM25), sub_index(pm10, PM10),
                     sub_index(np.asarray(o3) / UGM3_PER_PPB["o3"], O3_PPB),
                     sub_index(np.asarray(no2) / UGM3_PER_PPB["no2"], NO2_PPB)])
    have = np.isfinite(subs).any(axis=0)
    filled = np.where(np.isfinite(subs), subs, -1)
    dom = filled.argmax(axis=0)
    aqi = np.clip(np.round(filled.max(axis=0)), 0, 500)
    return np.where(have, aqi, np.nan), np.where(have, dom, 0)


def pack_aqi(aqi, dom):
    a = np.where(np.isfinite(aqi), aqi, 0).astype(np.uint16)
    v = a | (np.asarray(dom, dtype=np.uint16) << 9)
    return np.where(np.isfinite(aqi), v, 0xFFFF).astype("<u2")


# ---- pollen levels (US National Allergy Bureau scale, grains/m3) -------------
NAB = {"tree": (1, 15, 90, 1500), "grass": (1, 5, 20, 200), "weed": (1, 10, 50, 500)}
KIND = {"alder": "tree", "birch": "tree", "olive": "tree", "grass": "grass", "mugwort": "weed", "ragweed": "weed"}


def pollen_level(c, kind):
    """0 none, 1 low, 2 moderate, 3 high, 4 very high, 15 no data"""
    c = np.asarray(c, dtype=np.float64)
    lv = np.zeros(c.shape, dtype=np.uint8)
    for k, th in enumerate(NAB[kind]):
        lv = np.where(c >= th, k + 1, lv)
    return np.where(np.isfinite(c), lv, 15).astype(np.uint8)


def pack_pollen(levels):
    """levels: list of 6 arrays (same shape) -> uint8 array shape + (3,)"""
    b = [(levels[2*i] & 15) | ((levels[2*i + 1] & 15) << 4) for i in range(3)]
    return np.stack(b, axis=-1).astype(np.uint8)


# ---- cell-major binaries ------------------------------------------------------
def cell_major(per_step):
    """[T, ny, nx, k] (k bytes per step) -> bytes, cell after cell"""
    a = np.ascontiguousarray(np.moveaxis(per_step, 0, 2))   # ny, nx, T, k
    return a.tobytes()


# ---- maps (Web Mercator pictures) ---------------------------------------------
AQI_COL = [(50, (0, 228, 0)), (100, (255, 255, 0)), (150, (255, 126, 0)), (200, (255, 0, 0)),
           (300, (143, 63, 151)), (500, (126, 0, 35))]
POL_COL = {1: (120, 200, 120), 2: (255, 220, 60), 3: (255, 140, 40), 4: (220, 40, 40)}
MAP_N, MAP_S = 75.0, -60.0          # the map picture's latitude range (no ice caps)
MAP_W = 1440                        # picture width for 360 degrees (Europe adds detail)


def merc_y(lat):
    return math.log(math.tan(math.pi/4 + math.radians(lat)/2))


def merc_rows(n_rows):
    """latitude of each picture row's centre, north first"""
    y0, y1 = merc_y(MAP_N), merc_y(MAP_S)
    ys = y0 + (np.arange(n_rows) + 0.5) / n_rows * (y1 - y0)
    return np.degrees(2*np.arctan(np.exp(ys)) - np.pi/2)


def map_size():
    h = int(round(MAP_W * (merc_y(MAP_N) - merc_y(MAP_S)) / (2*math.pi)))
    return MAP_W, h


def sample(grid, field, lats, lons):
    """nearest cell of field [ny, nx] (row 0 north) at each (lat row, lon col); NaN outside"""
    i = np.round((grid["north"] - lats) / grid["step"]).astype(int)
    j = np.round((lons - grid["west"]) / grid["step"]).astype(int)
    ok_i = (i >= 0) & (i < grid["ny"]); ok_j = (j >= 0) & (j < grid["nx"])
    out = field[np.clip(i, 0, grid["ny"] - 1)][:, np.clip(j, 0, grid["nx"] - 1)]
    return np.where(ok_i[:, None] & ok_j[None, :], out, np.nan)


def aqi_rgba(aqi):
    """EPA colours; Good (0-50) is left see-through, so the map shows where the
    air is worse rather than painting the world green"""
    h, w = aqi.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    lo = -1
    for top, col in AQI_COL:
        m = np.isfinite(aqi) & (aqi > lo) & (aqi <= top)
        if top > 50:
            rgba[m, :3] = col
            rgba[m, 3] = 140
        lo = top
    return rgba


def land_mask(w, h, path):
    """True on land in the map picture (Natural Earth outlines from the app's
    land.json, widened ~2 px so coastal towns stay in). Sea-salt particles
    made the open oceans read "Moderate"; the map is for people on land."""
    from PIL import Image, ImageDraw, ImageFilter
    y0, y1 = merc_y(MAP_N), merc_y(MAP_S)
    im = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(im)
    for ring in json.load(open(path)):
        pts = []
        for k in range(0, len(ring) - 1, 2):
            lo, la = ring[k], max(min(ring[k + 1], 85.0), -85.0)
            pts.append(((lo + 180) / 360 * w, (merc_y(la) - y0) / (y1 - y0) * h))
        if len(pts) > 2:
            dr.polygon(pts, fill=255)
    im = im.filter(ImageFilter.MaxFilter(5))
    return np.asarray(im) > 0


def blend_europe(world_v, europe_v, lats, lons, egrid, ramp=3.0):
    """Europe's finer grid inside its box, faded into the world grid over the
    last `ramp` degrees so the box edge doesn't show (the two models differ)"""
    east = egrid["west"] + egrid["step"] * (egrid["nx"] - 1)
    south = egrid["north"] - egrid["step"] * (egrid["ny"] - 1)
    d = np.minimum.outer(np.minimum(lats - south, egrid["north"] - lats),
                         np.minimum(lons - egrid["west"], east - lons))
    wt = np.clip(d / ramp, 0, 1)
    both = np.isfinite(world_v) & np.isfinite(europe_v)
    out = np.where(both, wt * europe_v + (1 - wt) * world_v, world_v)
    return np.where(np.isfinite(out), out, europe_v)


def pollen_rgba(lv):
    h, w = lv.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    for k, col in POL_COL.items():
        m = lv == k
        rgba[m, :3] = col; rgba[m, 3] = 150
    return rgba


def png(rgba):
    """a plain RGBA PNG (same writer as the wind job)"""
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ---- reading CAMS netCDF --------------------------------------------------------
def open_all(path):
    import xarray as xr
    if zipfile.is_zipfile(path):
        d = path + ".d"
        zipfile.ZipFile(path).extractall(d)
        return [xr.open_dataset(f) for f in sorted(glob.glob(d + "/*.nc"))]
    return [xr.open_dataset(path)]


def to_grid(ds, var):
    """-> (array [T, ny, nx] float32, grid) with rows north first, lon -180..180 west first"""
    a = ds[var]
    lat = next(n for n in a.dims if "lat" in n); lon = next(n for n in a.dims if "lon" in n)
    tdim = [d for d in a.dims if d not in (lat, lon)]
    a = a.transpose(*tdim, lat, lon)
    v = np.asarray(a, dtype=np.float32).reshape(-1, a.sizes[lat], a.sizes[lon])
    LA = np.asarray(ds[lat], dtype=np.float64); LO = np.asarray(ds[lon], dtype=np.float64)
    if LA[0] < LA[-1]:
        v = v[:, ::-1]; LA = LA[::-1]
    LO = (LO + 180) % 360 - 180
    order = np.argsort(LO, kind="stable")
    v = v[:, :, order]; LO = LO[order]
    step = float(round(abs(LA[0] - LA[1]), 4))
    grid = {"west": round(float(LO[0]), 4), "north": round(float(LA[0]), 4), "step": step,
            "nx": int(v.shape[2]), "ny": int(v.shape[1])}
    return v, grid


def find(dsets, *names):
    for ds in dsets:
        for n in names:
            if n in ds.data_vars:
                return ds, n
    raise KeyError("none of %s in %s" % (names, [list(d.data_vars) for d in dsets]))


# ---- fetching -------------------------------------------------------------------
def fetch(day, work):
    import cdsapi
    key = os.environ.get("ADS_KEY", "").strip()
    if not key:
        raise RuntimeError("ADS_KEY is not set")
    c = cdsapi.Client(url="https://ads.atmosphere.copernicus.eu/api", key=key, quiet=True, progress=False)
    st = [str(h) for h in STEPS]
    reqs = {
        "eu": ("cams-europe-air-quality-forecasts", {
            "variable": list(EU_VARS.values()), "model": ["ensemble"], "level": ["0"], "type": ["forecast"],
            "time": ["00:00"], "leadtime_hour": st, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}),
        "gl": ("cams-global-atmospheric-composition-forecasts", {
            "variable": ["particulate_matter_2.5um", "particulate_matter_10um"], "type": ["forecast"],
            "time": ["00:00"], "leadtime_hour": st, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}),
        "gg": ("cams-global-atmospheric-composition-forecasts", {
            "variable": ["ozone", "nitrogen_dioxide"], "model_level": ["137"], "type": ["forecast"],
            "time": ["00:00"], "leadtime_hour": st, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}),
    }
    out = {}
    for k, (ds, rq) in reqs.items():
        p = os.path.join(work, k + ".zip")
        c.retrieve(ds, rq).download(p)
        out[k] = p
    return out


# ---- building -------------------------------------------------------------------
def world_fields(gl, gg):
    """world PM in kg/m3, ozone/NO2 as mass mixing ratio (kg/kg) -> ug/m3"""
    ds, n = find(gl, "pm2p5"); pm25, grid = to_grid(ds, n)
    ds, n = find(gl, "pm10"); pm10, _ = to_grid(ds, n)
    ds, n = find(gg, "go3", "o3"); o3, _ = to_grid(ds, n)
    ds, n = find(gg, "no2"); no2, _ = to_grid(ds, n)
    k = 1e9
    return {"pm2p5": pm25 * k, "pm10": pm10 * k, "o3": o3 * AIR_DENSITY * k, "no2": no2 * AIR_DENSITY * k}, grid


def europe_fields(eu):
    f, grid = {}, None
    names = {"pm2p5": "pm2p5_conc", "pm10": "pm10_conc", "o3": "o3_conc", "no2": "no2_conc",
             "alder": "apg_conc", "birch": "bpg_conc", "grass": "gpg_conc", "mugwort": "mpg_conc",
             "olive": "opg_conc", "ragweed": "rwpg_conc"}
    for k, n in names.items():
        ds, n2 = find(eu, n)
        f[k], grid = to_grid(ds, n2)
    return f, grid


LAND = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "land.json")


def build(run, W, wgrid, E, egrid, out, land=LAND):
    tag = run.strftime("%Y%m%d%H")
    T = len(STEPS)
    for name, F in (("world", W), ("europe", E)):
        for k, v in F.items():
            if v.shape[0] != T:
                raise RuntimeError("%s %s has %d steps, expected %d" % (name, k, v.shape[0], T))
    # point data
    wa, wd = us_aqi(W["pm2p5"], W["pm10"], W["o3"], W["no2"])
    wpack = pack_aqi(wa, wd)
    with open(os.path.join(out, "aqw-%s.bin" % tag), "wb") as fh:
        fh.write(cell_major(wpack.view(np.uint8).reshape(wpack.shape + (2,))))
    ea, ed = us_aqi(E["pm2p5"], E["pm10"], E["o3"], E["no2"])
    epack = pack_aqi(ea, ed).view(np.uint8).reshape(ea.shape + (2,))
    pol = pack_pollen([pollen_level(E[p], KIND[p]) for p in POLLEN])
    with open(os.path.join(out, "aqe-%s.bin" % tag), "wb") as fh:
        fh.write(cell_major(np.concatenate([epack, pol], axis=-1)))
    # map pictures
    w, h = map_size()
    lats = merc_rows(h)
    lons = -180 + (np.arange(w) + 0.5) * 360.0 / w
    on_land = land_mask(w, h, land)
    maps = []
    for s, f in enumerate(STEPS):
        a = blend_europe(sample(wgrid, wa[s], lats, lons), sample(egrid, ea[s], lats, lons), lats, lons, egrid)
        a = np.where(on_land, a, np.nan)
        with open(os.path.join(out, "aqm-%s-f%02d.png" % (tag, f)), "wb") as fh:
            fh.write(png(aqi_rgba(a)))
        lv = np.max(np.stack([np.where(x == 15, 0, x) for x in (pollen_level(E[p][s], KIND[p]) for p in POLLEN)]), axis=0)
        pl = sample(egrid, lv.astype(np.float64), lats, lons)
        pl = np.where(on_land, pl, np.nan)
        with open(os.path.join(out, "pol-%s-f%02d.png" % (tag, f)), "wb") as fh:
            fh.write(png(pollen_rgba(np.where(np.isfinite(pl), pl, 0).astype(np.uint8))))
        maps.append({"f": f, "valid": iso(run + dt.timedelta(hours=f)),
                     "aqi": "aqm-%s-f%02d.png" % (tag, f), "pollen": "pol-%s-f%02d.png" % (tag, f)})
    m = {
        "v": 1, "source": "Copernicus Atmosphere Monitoring Service (CAMS)", "run": iso(run),
        "made": iso(dt.datetime.now(dt.timezone.utc)),
        "credit": "Generated using Copernicus Atmosphere Monitoring Service information",
        "steps": [iso(run + dt.timedelta(hours=f)) for f in STEPS],
        "world": dict(wgrid, file="aqw-%s.bin" % tag, bytes=2),
        "europe": dict(egrid, file="aqe-%s.bin" % tag, bytes=5, pollen=POLLEN),
        "encoding": {"aqi": "uint16 LE: bits 0-8 US AQI (estimated), bits 9-10 main pollutant "
                            "(0 PM2.5, 1 PM10, 2 ozone, 3 NO2); 0xFFFF no data",
                     "pollen": "3 bytes, a nibble per type in 'pollen' order (low nibble first): "
                               "0 none, 1 low, 2 moderate, 3 high, 4 very high, 15 no data",
                     "cell": "row 0 = north, col 0 = west; offset = (row*nx + col) * steps * bytes"},
        "map": {"west": -180, "east": 180, "north": MAP_N, "south": MAP_S, "projection": "EPSG:3857",
                "width": w, "height": h, "hours": maps},
    }
    with open(os.path.join(out, "aq-manifest.json"), "w") as fh:
        json.dump(m, fh, separators=(",", ":"))
    return m


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%MZ")


def main(argv):
    if not argv or argv[0].startswith("-"):
        sys.exit(__doc__)
    out = argv[0]
    skip = argv[argv.index("--skip-run") + 1] if "--skip-run" in argv else ""
    os.makedirs(out, exist_ok=True)
    work = os.path.join(out, "_work"); os.makedirs(work, exist_ok=True)
    today = dt.datetime.now(dt.timezone.utc).date()
    days = [argv[argv.index("--day") + 1]] if "--day" in argv else [today.isoformat(), (today - dt.timedelta(days=1)).isoformat()]
    for day in days:
        if skip and day.replace("-", "") == skip[:8]:
            print("run %s is already published" % skip)
            return 3
        try:
            files = fetch(day, work)
        except Exception as e:                      # today's run not out yet: try yesterday's
            print("::warning::CAMS %s 00 UTC: %s" % (day, e))
            continue
        W, wgrid = world_fields(open_all(files["gl"]), open_all(files["gg"]))
        E, egrid = europe_fields(open_all(files["eu"]))
        run = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
        m = build(run, W, wgrid, E, egrid, out)
        print("written run %s: world %dx%d, Europe %dx%d, %d steps" %
              (m["run"], wgrid["nx"], wgrid["ny"], egrid["nx"], egrid["ny"], len(STEPS)))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
