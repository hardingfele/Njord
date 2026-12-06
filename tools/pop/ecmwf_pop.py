#!/usr/bin/env python3
"""Njord Weather - chance of rain/snow worldwide from ECMWF's ensemble (build 67).

Run by .github/workflows/pop.yml twice a day. Takes the newest ECMWF IFS
ensemble run from ECMWF's free open data (CC BY 4.0, commercial use allowed):
50 forecasts (on the 2026-12-06 test run the index carried no control-run tp;
it is used whenever it is there),
total precipitation, 0.25 deg.

For each time window the chance of rain/snow is the share of the forecasts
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

usage: ecmwf_pop.py OUT_DIR [--skip-run YYYYMMDDHH]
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


# ---- downloading -------------------------------------------------------------
# ECMWF open data is on two mirrors with the same layout (Azure's copy stopped
# allowing public reads - HTTP 409 - on the 2026-12-06 test run). Run 1 used the
# ecmwf-opendata client against AWS and was throttled (HTTP 503) for an hour;
# here each step's .index is read and only the tp fields are fetched with HTTP
# range requests, several steps at once, with short retries that move on to
# the next mirror.
MIRRORS = ["https://data.ecmwf.int/forecasts",
           "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"]
UA = "NjordWeather/1.0 (https://longshiplabs.llc; contact@longshiplabs.llc)"


def step_url(base, run, s, ext):
    d, h = run.strftime("%Y%m%d"), run.strftime("%H")
    return f"{base}/{d}/{h}z/ifs/0p25/enfo/{d}{h}0000-{s}h-enfo-ef.{ext}"


def http(url, rng=None, timeout=60):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Range": f"bytes={rng[0]}-{rng[1]}"} if rng else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if rng and r.status != 206:
            raise IOError(f"range ignored ({r.status})")
        return r.read()


def tp_ranges(index_text):
    """.index lines (JSON) -> merged (start, end) byte ranges of the tp fields of the control and
    perturbed members, and how many fields that is."""
    rs = []
    for line in index_text.splitlines():
        line = line.strip()
        if not line: continue
        e = json.loads(line)
        if e.get("param") == "tp" and e.get("type") in ("cf", "pf"):
            rs.append((int(e["_offset"]), int(e["_offset"]) + int(e["_length"]) - 1))
    rs.sort()
    merged = []
    for a, b in rs:
        if merged and a <= merged[-1][1] + 1: merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else: merged.append((a, b))
    return merged, len(rs)


def fetch_step(run, s, path, log=print):
    """Download step s's tp fields into path. Tries each mirror, a few times each."""
    import time
    last = None
    for attempt in range(6):
        base = MIRRORS[attempt % len(MIRRORS)]
        try:
            idx = http(step_url(base, run, s, "index")).decode()
            ranges, n = tp_ranges(idx)
            if not n:
                raise ValueError("no tp fields in the index")
            with open(path, "wb") as f:
                for a, b in ranges:
                    f.write(http(step_url(base, run, s, "grib2"), (a, b), timeout=180))
            return n
        except Exception as e:
            last = e
            log(f"  step {s}: {base.split('/')[2]} failed ({e}); retrying")
            time.sleep(min(30, 3 * (attempt + 1)))
    raise IOError(f"step {s}: all mirrors failed ({last})")


def newest_run(now=None):
    """Newest 00/12 UTC run whose last step is on a mirror."""
    now = now or dt.datetime.now(dt.timezone.utc)
    t = now.replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=12 if t.hour >= 12 else 0)
    for _ in range(6):
        for base in MIRRORS:
            try:
                http(step_url(base, t, STEPS[-1], "index"), timeout=30)
                return t.replace(tzinfo=None)
            except Exception:
                pass
        t -= dt.timedelta(hours=12)
    raise IOError("no complete ensemble run found on any mirror")


def main(argv):
    args = argv[1:]
    if not args:
        print(__doc__); return 1
    out_dir = args[0]
    skip = args[args.index("--skip-run") + 1] if "--skip-run" in args else ""
    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "_work"); os.makedirs(work, exist_ok=True)

    run = newest_run()
    run_id = run.strftime("%Y%m%d%H")
    print(f"newest complete ensemble run: {run_id}", flush=True)
    if run_id == skip:
        print("already published"); return 3

    # 1. download every step, several at once (steps without tp, like 0, may be missing)
    from concurrent.futures import ThreadPoolExecutor
    import time
    t0 = time.time()
    paths = {s: os.path.join(work, f"tp-{s:03d}.grib2") for s in STEPS}
    def get(s):
        try:
            return s, fetch_step(run, s, paths[s], log=lambda m: print(m, flush=True)), None
        except Exception as e:
            return s, 0, e
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = {s: (n, e) for s, n, e in ex.map(get, STEPS)}
    size = sum(os.path.getsize(p) for p in paths.values() if os.path.exists(p))
    print(f"downloaded {sum(1 for n, e in res.values() if n)} steps, {size / 1e9:.2f} GB in {time.time() - t0:.0f} s", flush=True)
    bad = [s for s, (n, e) in res.items() if e is not None and s != 0]
    if bad:
        raise IOError(f"steps not downloaded: {bad} ({res[bad[0]][1]})")

    # 2. count wet members window by window, in order
    windows, meta, prev, prev_step, members_seen = [], [], None, None, None
    for s in STEPS:
        path = paths[s]
        if res[s][1] is not None:                         # only ever step 0: all zeros by definition
            print(f"step 0 not available ({res[s][1]}); using zeros")
            prev, prev_step = "zeros", 0
            continue
        cur = read_members(path)
        os.remove(path)
        # members are matched by number: one missing at a step is dropped for that window only
        if prev is None or isinstance(prev, str):
            nums = sorted(cur)
        else:
            nums = sorted(set(cur) & set(prev))
            if len(nums) < 0.8 * len(prev):
                raise ValueError(f"step {s}: only {len(nums)} members in common with the step before ({len(prev)})")
        mat = np.stack([cur[k] for k in nums])
        if members_seen is None: members_seen = len(nums)
        if prev is not None:
            p = np.zeros_like(mat) if isinstance(prev, str) else np.stack([prev[k] for k in nums])
            w = pop_window(p, mat)
            windows.append(w.reshape(NY, NX))
            a, b = run + dt.timedelta(hours=prev_step), run + dt.timedelta(hours=s)
            meta.append({"start": a.strftime("%Y-%m-%dT%H:%MZ"), "end": b.strftime("%Y-%m-%dT%H:%MZ")})
            ok = w[w != MISSING]
            print(f"  +{s:3d} h: {mat.shape[0]} members, cells with data {ok.size}, "
                  f"share of cells at 50%+ {100 * (ok >= 50).mean():.1f}%", flush=True)
        members_seen = min(members_seen, len(nums))
        prev, prev_step = cur, s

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
