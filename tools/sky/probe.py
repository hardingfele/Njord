"""One-off: list GOES-19 L2 cloud products and dump the newest CCLC/ACMC headers."""
import datetime as dt, re, sys, urllib.request
import netCDF4
B = "https://noaa-goes19.s3.amazonaws.com"
def ls(prefix, delim=True):
    u = f"{B}/?list-type=2&prefix={prefix}" + ("&delimiter=/" if delim else "")
    x = urllib.request.urlopen(u, timeout=60).read().decode()
    return re.findall(r"<Prefix>([^<]+)</Prefix>", x)[1:] if delim else re.findall(r"<Key>([^<]+)</Key>", x)
print([p for p in ls("ABI-L2-") if "C" in p][:80])
now = dt.datetime.utcnow()
for prod in ("ABI-L2-CCLC", "ABI-L2-ACMC", "ABI-L2-ACHAC"):
    for back in range(0, 3):
        t = now - dt.timedelta(hours=back)
        keys = ls(f"{prod}/{t:%Y}/{t:%j}/{t:%H}/", delim=False)
        if keys: break
    print(prod, len(keys), keys[-1] if keys else None)
    if not keys: continue
    urllib.request.urlretrieve(f"{B}/{keys[-1]}", "f.nc")
    import os; print("bytes", os.path.getsize("f.nc"))
    d = netCDF4.Dataset("f.nc")
    for k, v in d.variables.items():
        a = {n: v.getncattr(n) for n in v.ncattrs() if n in ("long_name", "units", "scale_factor", "add_offset", "_FillValue", "flag_values", "flag_meanings", "valid_range")}
        print(" ", k, v.dimensions, v.shape, v.dtype, a)
    print("  global", {n: d.getncattr(n) for n in ("spatial_resolution", "time_coverage_start", "scene_id") if n in d.ncattrs()})
