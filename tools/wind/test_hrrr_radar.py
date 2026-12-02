#!/usr/bin/env python3
"""Offline checks for hrrr_radar.py (build 64) - no network, no pygrib.

Puts a known storm field on HRRR's real 3 km Lambert grid and runs the
forecast-radar job end to end through a fake bucket: .idx parsing, the
0.05 degree max binning (cores keep their strength, no holes inside the
domain), the PNG bytes and the manifest.
  python3 tools/wind/test_hrrr_radar.py [COPY_TO_DIR]
"""
import datetime as dt
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr_radar as R  # noqa: E402
import hrrr_wind as H  # noqa: E402
from test_hrrr_wind import check, hrrr_grid, png_rgba  # noqa: E402


def storm(lat, lon):
    """a 55 dBZ cell over Kansas inside a 25 dBZ rain shield; -10 (nothing) elsewhere"""
    d2 = (lat - 38.5) ** 2 + ((lon + 98.0) * 0.78) ** 2
    shield = np.where(d2 < 4.0, 25.0, -10.0)
    core = 55.0 * np.exp(-d2 / 0.08)
    return np.maximum(shield, np.where(core > 30, core, -10.0))


def main():
    idx = ("40:1000:d=2026120112:TMP:surface:1 hour fcst:\n"
           "41:2000:d=2026120112:REFC:entire atmosphere:1 hour fcst:\n"
           "42:3500:d=2026120112:RETOP:cloud top:1 hour fcst:\n")
    check(H.idx_ranges(idx, (R.FIELD,)) == [[2000, 3499]], "idx: REFC byte range")

    lat, lon = hrrr_grid(3000.0)
    dbz = storm(lat, lon)
    dbz[0, 0] = np.nan                                  # a missing point must not break anything

    calls = []

    def get(url, rng=None, **k):
        calls.append((url, rng))
        return idx.encode() if url.endswith(".idx") else b"GRIB" + b"\0" * (rng[1] - rng[0] - 3)

    out = tempfile.mkdtemp()
    run = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)
    m = R.build(run, R.HOURS, out, get=get, dec=lambda g, t: (dbz, lat, lon))
    check(len(m["hours"]) == 18 and m["hours"][0]["file"] == "rad-2026120112-f01.png"
          and m["hours"][-1]["valid"] == "2026-12-02T06:00Z", "manifest: f01..f18, run-keyed names, valid times")
    mj = json.load(open(os.path.join(out, "radar-manifest.json")))
    check(mj["grid"]["nx"] == 1181 and mj["grid"]["ny"] == 521 and mj["dbz"]["k"] == 3, "manifest: 1181 x 521 grid, dBZ x 3")
    check(sum(1 for c in calls if c[1] is not None) == 18, "one range request per hour")

    px = png_rgba(open(os.path.join(out, m["hours"][0]["file"]), "rb").read())
    check(px.shape == (521, 1181, 4) and (px[..., 3] == 255).all(), "png: 1181 x 521, opaque")
    mask = px[..., 2] == 255
    check(mask.mean() > 0.85, "png: HRRR covers %.0f%% of the box" % (100 * mask.mean()))
    # no holes inside the domain: every interior cell of a row has data
    holes = 0
    for row in mask[20:-20]:
        w = np.flatnonzero(row)
        if len(w):
            holes += int((~row[w[0]:w[-1] + 1]).sum())
    check(holes == 0, "png: no holes inside the domain (%d)" % holes)
    d = px[..., 0].astype(float) / 3.0
    j, i = int(round((50 - 38.5) / .05)), int(round((-98.0 + 125) / .05))
    check(abs(d[j, i] - 55) < 2, "png: the storm core keeps its strength (%.1f dBZ)" % d[j, i])
    j2, i2 = int(round((50 - 37.3) / .05)), int(round((-98.0 + 125) / .05))
    check(abs(d[j2, i2] - 25) < 0.5, "png: the rain shield (%.1f dBZ)" % d[j2, i2])
    j3, i3 = int(round((50 - 45.0) / .05)), int(round((-85.0 + 125) / .05))
    check(d[j3, i3] == 0 and mask[j3, i3], "png: dry inside the domain is 0")
    check(not mask[-1, -1] and px[-1, -1, 0] == 0, "png: outside the domain (24N 66W, off the Bahamas) is marked")
    sz = os.path.getsize(os.path.join(out, m["hours"][0]["file"]))
    print("size: %d KB per hour" % (sz // 1024))
    check(sz < 400 * 1024, "png: small enough (%d KB)" % (sz // 1024))
    if len(sys.argv) > 1:
        import shutil
        shutil.copytree(out, sys.argv[1], dirs_exist_ok=True)
        print("copied to", sys.argv[1])
    if check.fail:
        print(check.fail, "failed"); sys.exit(1)
    print("all forecast radar checks passed")


if __name__ == "__main__":
    main()
