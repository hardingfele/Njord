"""Njord air quality - step 1: a test fetch from the Copernicus Atmosphere
Data Store (CAMS), to learn how long the queue takes and how big the files
are before deciding how the app gets the data. Publishes nothing.

Needs ADS_KEY (a personal access token from ads.atmosphere.copernicus.eu/profile).
Licence: Copernicus licence, free incl. commercial use, with attribution
("Generated using Copernicus Atmosphere Monitoring Service information").
"""
import datetime as dt, os, sys, time, zipfile, glob
import cdsapi, numpy as np, xarray as xr

key = os.environ.get("ADS_KEY", "").strip()
if not key:
    sys.exit("ADS_KEY is not set")
c = cdsapi.Client(url="https://ads.atmosphere.copernicus.eu/api", key=key, quiet=False, progress=False)

STEPS = [str(h) for h in range(0, 97, 3)]
POINTS = {"Brussels": (50.85, 4.35), "Tromso": (69.65, 18.96), "Willmar MN": (45.12, -95.04)}

def get(name, dataset, req, out):
    t0 = time.time()
    try:
        c.retrieve(dataset, req).download(out)
    except Exception as e:
        print(f"::warning::{name}: request failed: {e}")
        return None
    print(f"{name}: {os.path.getsize(out)/1e6:.1f} MB in {time.time()-t0:.0f} s")
    return out

def opened(path):
    if zipfile.is_zipfile(path):
        d = path + ".d"; zipfile.ZipFile(path).extractall(d)
        return [xr.open_dataset(f) for f in sorted(glob.glob(d + "/*.nc"))]
    return [xr.open_dataset(path)]

def show(dsets):
    for ds in dsets:
        print("  dims:", dict(ds.sizes))
        for v in ds.data_vars:
            a = ds[v]
            print(f"  {v}: {a.attrs.get('long_name', '')} [{a.attrs.get('units', '')}] dims={a.dims}")
        lat = next(n for n in ds.coords if "lat" in n); lon = next(n for n in ds.coords if "lon" in n)
        LA = np.asarray(ds[lat]); LO = np.asarray(ds[lon])
        print(f"  lat {LA[0]:.2f}..{LA[-1]:.2f}, lon {LO[0]:.2f}..{LO[-1]:.2f} (first..last)")
        for pn, (la, lo) in POINTS.items():
            if not (LA.min() - 0.5 <= la <= LA.max() + 0.5): continue
            dlo = np.abs(((LO - lo) + 180) % 360 - 180)            # works for -180..180 and 0..360
            if dlo.min() > 1: continue
            i, j = int(np.abs(LA - la).argmin()), int(dlo.argmin())
            vals = {}
            for v in ds.data_vars:
                a = ds[v]
                if lat not in a.dims: continue
                x = np.asarray(a.isel({lat: i, lon: j})).ravel()
                vals[v] = np.round(x[:4].astype(float), 2).tolist()
            print(f"  {pn}: first steps {vals}")

today = dt.datetime.now(dt.timezone.utc).date()
for back in (0, 1):
    day = (today - dt.timedelta(days=back)).isoformat()
    eu = get("Europe (air quality + pollen)", "cams-europe-air-quality-forecasts", {
        "variable": ["particulate_matter_2.5um", "particulate_matter_10um", "ozone", "nitrogen_dioxide",
                     "alder_pollen", "birch_pollen", "grass_pollen", "mugwort_pollen", "olive_pollen", "ragweed_pollen"],
        "model": ["ensemble"], "level": ["0"], "type": ["forecast"], "time": ["00:00"],
        "leadtime_hour": STEPS, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}, "eu.zip")
    if eu: break
gl = get("World (PM2.5, PM10)", "cams-global-atmospheric-composition-forecasts", {
    "variable": ["particulate_matter_2.5um", "particulate_matter_10um"], "type": ["forecast"], "time": ["00:00"],
    "leadtime_hour": STEPS, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}, "gl.zip")
gg = get("World (ozone, NO2 at the surface)", "cams-global-atmospheric-composition-forecasts", {
    "variable": ["ozone", "nitrogen_dioxide"], "model_level": ["137"], "type": ["forecast"], "time": ["00:00"],
    "leadtime_hour": STEPS, "date": [f"{day}/{day}"], "data_format": "netcdf_zip"}, "gg.zip")
for name, f in (("Europe", eu), ("World PM", gl), ("World gases", gg)):
    if f:
        print(f"--- {name} ({day})"); show(opened(f))
if not (eu and gl and gg):
    sys.exit(1)
