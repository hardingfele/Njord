#!/usr/bin/env python3
"""Njord Weather - chance of rain/snow worldwide from ECMWF's ensemble (build 67).

Run by .github/workflows/pop.yml twice a day. Takes the newest ECMWF IFS
ensemble run from ECMWF's free open data (CC BY 4.0, commercial use allowed):
51 forecasts (1 control + 50 perturbed), total precipitation, 0.25 deg.

For each time window the chance of rain/snow is the share of the 51 forecasts
with at least THRESH_MM of precipitation in that window:

  - every 3 hours to 144 h (6 days), then every 6 hours to 240 h (10 days)
  - THRESH_MM = 0.25 mm (0.01 inch), the amount NOAA counts as "measurable",
    so the chances read like NOAA's in the US

Writes into OUT_DIR:

  pop-RUN.bin       cell-major: for each cell (row 0 = 90N, col 0 = 180W,
                    0.25 deg) its T windows as one byte each: 0..100 = chance
                    in %, 255 = no data
  pop-manifest.json run, windows (start/end ISO UTC), grid and the file

The phone never downloads the .bin: Njord's Cloudflare relay answers
/pop?lat=&lon= by reading one cell's T bytes with an HTTP range request.

Credit (CC BY 4.0, required): "Contains modified ECMWF data (CC BY 4.0)".

usage: ecmwf_pop.py OUT_DIR [--skip-run YYYYMMDDHH] [--source aws|ecmwf|azure]
Exit codes: 0 written, 3 nothing new, 1 failed.
"""
import datetime as dt
import json
import os
import sys

import numpy as np

THRESH_MM = 0.25
STEPS = list(range(0, 145, 3)) + list(range(150, 241, 6))   # forecast hours; windows end at each step after 0
NY, NX, RES = 721, 1440, 0.25
MISSING = 255


def pop_window(prev_mm, cur_mm, thresh=THRESH_MM):
    """prev_mm, cur_mm: (members, cells) accumulated precipitation in mm since the
    run started. Returns uint8 (cells,) = % of members with >= thresh in between.
    NaN in either (no data) for a member drops that member; no members -> 255."""
    d = cur_mm - prev_mm
    ok = np.isfinite(d)
    wet = (d >= thresh - 1e-6) & ok
    n = ok.sum(axis=0)
    pct = np.where(n > 0, np.rint(100.0 * wet.sum(axis=0) / np.maximum(n, 1)), MISSING)
    return pct.astype(np.uint8)


def to_standard_grid(vals, ni, nj, lat1, lon1, jpos):
    """One GRIB field's values (row-major, as eccodes gives them) onto Njord's
    grid: rows north->south from 90N, columns west->east from 180W."""
    a = np.asarray(vals, dtype=np.float32).reshape(nj, ni)
    if jpos:                       # rows run south->north: flip
        a = a[::-1]
        lat1 = lat1 + (nj - 1) * RES
    if (ni, nj) != (NX, NY) or abs(lat1 - 90) > 1e-3:
        raise ValueError(f"unexpected grid {ni}x{nj} starting at {lat1}N")
    # columns: roll so column 0 is 180W (open data has used both 0E and 180W starts)
    shift = int(round((((lon1 + 180) % 360)) / RES)) % NX
    return np.roll(a, shift, axis=1) if shift else a


def cell_major(windows):
    """(T, NY, NX) uint8 -> bytes laid out cell by cell, T bytes each."""
    return np.ascontiguousarray(np.transpose(windows, (1, 2, 0))).tobytes()


def read_members(path):
    """All members of one step from a GRIB file -> (members, NY*NX) mm."""
    import eccodes
    out = {}
    with open(path, "rb") as f:
        while True:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                num = eccodes.codes_get(gid, "number")
                ni, nj = eccodes.codes_get(gid, "Ni"), eccodes.codes_get(gid, "Nj")
                lat1 = eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees")
                lon1 = eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees")
                jpos = eccodes.codes_get(gid, "jScansPositively")
                eccodes.codes_set(gid, "missingValue", 9.999e20)
                v = eccodes.codes_get_values(gid)
                v = np.where(v >= 9.99e20, np.nan, v)
                out[num] = to_standard_grid(v * 1000.0, ni, nj, lat1, lon1, jpos).ravel()   # m -> mm
            finally:
                eccodes.codes_release(gid)
    if not out:
        raise ValueError(f"no fields in {path}")
    return out


def main(argv):
    args = argv[1:]
    if not args:
        print(__doc__); return 1
    out_dir = args[0]
    skip = args[args.index("--skip-run") + 1] if "--skip-run" in args else ""
    source = args[args.index("--source") + 1] if "--source" in args else "aws"
    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "_work"); os.makedirs(work, exist_ok=True)

    from ecmwf.opendata import Client
    client = Client(source=source)
    run = client.latest(stream="enfo", type="pf", param="tp", step=STEPS[-1])
    run_id = run.strftime("%Y%m%d%H")
    print(f"newest complete ensemble run: {run_id}")
    if run_id == skip:
        print("already published"); return 3

    windows, meta, prev, prev_step, members_seen = [], [], None, None, None
    for s in STEPS:
        path = os.path.join(work, f"tp-{s:03d}.grib2")
        cur = None
        try:
            client.retrieve(date=run.strftime("%Y%m%d"), time=run.hour, stream="enfo",
                            type=["cf", "pf"], param="tp", step=s, target=path)
            cur = read_members(path)
        except Exception as e:
            if s != 0:
                raise
            print(f"step 0 not available ({e}); it is all zeros by definition")
        finally:
            if os.path.exists(path): os.remove(path)
        if cur is None:                                   # only ever step 0
            prev, prev_step = "zeros", 0
            continue
        nums = sorted(cur)
        mat = np.stack([cur[k] for k in nums])
        if members_seen is None: members_seen = len(nums)
        if prev is not None:
            p = np.zeros_like(mat) if isinstance(prev, str) else prev
            if p.shape != mat.shape:
                raise ValueError(f"step {s}: {mat.shape[0]} members, previous step had {p.shape[0]}")
            w = pop_window(p, mat)
            windows.append(w.reshape(NY, NX))
            t0, t1 = run + dt.timedelta(hours=prev_step), run + dt.timedelta(hours=s)
            meta.append({"start": t0.strftime("%Y-%m-%dT%H:%MZ"), "end": t1.strftime("%Y-%m-%dT%H:%MZ")})
            ok = w[w != MISSING]
            print(f"  +{s:3d} h: {mat.shape[0]} members, cells with data {ok.size}, "
                  f"share of cells at 50%+ {100 * (ok >= 50).mean():.1f}%")
        prev, prev_step = mat, s

    if len(windows) != len(STEPS) - 1:
        raise ValueError(f"only {len(windows)} windows of {len(STEPS) - 1}")
    arr = np.stack(windows)
    fname = f"pop-{run_id}.bin"
    with open(os.path.join(out_dir, fname), "wb") as f:
        f.write(cell_major(arr))
    man = {"run": run.strftime("%Y-%m-%dT%H:%MZ"), "file": fname, "windows": meta,
           "north": 90.0, "west": -180.0, "step": RES, "ny": NY, "nx": NX, "missing": MISSING,
           "members": members_seen, "threshold_mm": THRESH_MM,
           "source": "ECMWF IFS ensemble (open data)",
           "credit": "Contains modified ECMWF data (CC BY 4.0)"}
    with open(os.path.join(out_dir, "pop-manifest.json"), "w") as f:
        json.dump(man, f, separators=(",", ":"))
    print(f"wrote {fname}: {arr.shape[0]} windows, {os.path.getsize(os.path.join(out_dir, fname)) / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as e:
        print(f"::error::{e}", file=sys.stderr)
        raise
