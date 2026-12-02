#!/usr/bin/env python3
"""Offline checks for gfs_wind.py and release_keep.py (build 64) - no network, no pygrib.

Puts a known wind and pressure field on GFS's 0.25 degree grid (90N..90S,
0E..359.75E), runs the job end to end through a fake bucket and decodes the
0.5 degree PNGs back. Checks: the bucket paths, .idx parsing and checking
(PRMSL, cycle and hour), cycle choice and "nothing new", the regrid and the
longitude reorder (a feature at 10E lands in column (10 + 180) / 0.5), the
seam at 180, flipped and wrong grids, the manifest, and the per-model
release clean-up.
  python3 tools/wind/test_gfs_wind.py
"""
import datetime as dt
import json
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gfs_wind as G  # noqa: E402
import release_keep as K  # noqa: E402
from test_hrrr_wind import check, png_rgba  # noqa: E402


def gfs_grid():
    lat = 90.0 - np.arange(G.SRC_NY) * 0.25
    lon = np.arange(G.SRC_NX) * 0.25
    return np.meshgrid(lat, lon, indexing="ij")


def bump(lat, lon, clat, clon, r=4.0):
    dlon = ((lon - clon + 180.0) % 360.0) - 180.0
    return np.exp(-((lat - clat) ** 2 + (dlon * np.cos(np.radians(lat))) ** 2) / (2 * r * r))


def true_fields(lat, lon):
    """trade-wind/westerly bands, a 20 m/s southerly jet at 50N 10E, a 15 m/s
    westerly blob astride the date line at 30S 180, and a 970 hPa low at 50N 10E"""
    u = 8.0 * np.sin(np.radians(3 * lat)) * np.cos(np.radians(lat)) + 15.0 * bump(lat, lon, -30, 180)
    v = 20.0 * bump(lat, lon, 50, 10)
    p = 1013.0 - 43.0 * bump(lat, lon, 50, 10, 6.0) + 10.0 * np.cos(np.radians(2 * lat))
    return u, v, p


def idx_text(run, f, with_p=True):
    t = "anl" if f == 0 else "%d hour fcst" % f
    d = run.strftime("%Y%m%d%H")
    rows = ["1:0:d=%s:PRMSL:mean sea level:%s:" % (d, t) if with_p else "1:0:d=%s:HGT:surface:%s:" % (d, t),
            "2:1000:d=%s:TMP:2 m above ground:%s:" % (d, t),
            "3:2000:d=%s:UGRD:10 m above ground:%s:" % (d, t),
            "4:3000:d=%s:VGRD:10 m above ground:%s:" % (d, t),
            "5:4000:d=%s:GUST:surface:%s:" % (d, t)]
    return "\n".join(rows) + "\n"


def main():
    run = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)

    # bucket layout
    check(G.run_url(run, 3) == "https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.20261201/12/atmos/gfs.t12z.pgrb2.0p25.f003",
          "url: gfs.YYYYMMDD/HH/atmos/gfs.tHHz.pgrb2.0p25.fFFF")

    # .idx: ranges incl. PRMSL, and the cycle/hour check
    t = idx_text(run, 6)
    check(G.H.idx_ranges(t, G.FIELDS) == [[2000, 2999], [3000, 3999]], "idx: U and V ranges")
    check(G.H.idx_ranges(t, (G.PFIELD,)) == [[0, 999]], "idx: PRMSL range")
    G.check_idx(t, run, 6, G.FIELDS + (G.PFIELD,))
    check(True, "idx: right cycle and hour pass")
    for bad, what in ((idx_text(run - dt.timedelta(hours=6), 6), "older cycle"), (idx_text(run, 9), "wrong hour")):
        try:
            G.check_idx(bad, run, 6, G.FIELDS)
            check(False, "idx: %s rejected" % what)
        except ValueError as e:
            check("expected" in str(e), "idx: %s rejected (%s)" % (what, e))
    sub = "1:0:d=x:UGRD:10 m above ground:anl:\n1.2:0:d=x:VGRD:10 m above ground:anl:\n2:500:d=x:TMP:2 m:anl:\n"
    check(G.H.idx_ranges(sub) == [[0, 499], [0, 499]], "idx: U/V sharing one message (sub-messages) -> one valid range")

    # cycles
    now = dt.datetime(2026, 12, 1, 15, 25, tzinfo=dt.timezone.utc)
    cs = G.candidate_runs(now)
    check([c.hour for c in cs] == [12, 6, 0, 18] and cs[-1].day == 30, "cycles: 12, 06, 00, 18Z the day before")

    lat, lon = gfs_grid()
    tu, tv, tp = true_fields(lat, lon)
    calls = []

    def get(url, rng=None, **k):
        calls.append((url, rng))
        if url.endswith(".idx"):
            f = int(url.split(".f")[-1][:3])
            r = dt.datetime.strptime(url.split("/gfs.")[1][:8], "%Y%m%d").replace(
                hour=int(url.split("/")[4]), tzinfo=dt.timezone.utc)
            return idx_text(r, f).encode()
        return b"GRIB\0\0\0\x02" + b"\0" * ((rng[1] - rng[0] + 1 - 8) if rng[1] is not None else 100)

    state = {"flip": False}

    def dec(g, tmp):
        if state["flip"]:
            return tu[::-1], tv[::-1], lat[::-1], lon[::-1], tp[::-1] * 1.0
        return tu, tv, lat, lon, tp

    # 12Z not complete yet, 06Z complete, 06Z already published -> nothing new, quickly
    head = lambda u: "/gfs.20261201/06/" in u or "/gfs.20261201/00/" in u
    out = tempfile.mkdtemp()
    check(G.main(["x", out, "--skip-run", "2026120106"], now=now, head=head, get=get, dec=dec) == 3 and not calls,
          "skip: published cycle is the newest complete -> exit 3, no downloads")
    check(G.main(["x", out, "--skip-run", "2026120112"], now=now, head=lambda u: 1 / 0, get=get, dec=dec) == 3,
          "skip: newest possible cycle already published -> exit 3 without even a HEAD")
    check(G.main(["x", out], now=now, head=lambda u: False, get=get, dec=dec) == 1 and not os.listdir(out),
          "nothing in the bucket (e.g. a wrong path) -> exit 1, nothing written")

    code = G.main(["x", out, "--skip-run", "2026120100"], now=now, head=head, get=get, dec=dec)
    check(code == 0, "newer complete cycle (06Z) -> written")
    check(all(c[0].startswith(G.BUCKET + "/gfs.20261201/06/atmos/gfs.t06z.pgrb2.0p25.f0") for c in calls),
          "fetches only the 06Z cycle's files")
    check(all(c[1] is not None for c in calls if not c[0].endswith(".idx")), "only range requests for GRIB data")
    check(sum(1 for c in calls if c[1] is not None) == 3 * 7, "three range requests per hour (U, V, PRMSL)")
    mj = json.load(open(os.path.join(out, G.MANIFEST)))
    check(mj["source"] == "NOAA GFS" and mj["run"] == "2026-12-01T06:00Z", "manifest: source and run")
    check(mj["grid"] == {"west": -180.0, "north": 90.0, "east": 179.5, "south": -90.0, "step": 0.5,
                         "nx": 720, "ny": 361, "wrap": True} and mj["scale"] == 40, "manifest: grid 720 x 361, scale 40")
    check([h["file"] for h in mj["hours"]] == ["gwind-2026120106-f%02d.png" % f for f in G.HOURS] and
          mj["hours"][-1]["valid"] == "2026-12-02T00:00Z", "manifest: 7 hours, gwind- names, valid times")
    check(mj.get("pres", {}).get("base") == 950.0 and mj["pres"]["step"] == 0.5, "manifest: pressure encoding")
    check(sorted(os.listdir(out)) == sorted([G.MANIFEST] + [h["file"] for h in mj["hours"]]),
          "out folder: gwind files and global-manifest.json only")

    px = png_rgba(open(os.path.join(out, mj["hours"][0]["file"]), "rb").read())
    check(px.shape == (361, 720, 4) and (px[..., 3] == 255).all() and (px[..., 2] > 0).all(), "png: 720 x 361, opaque, all data")
    du = (px[..., 0].astype(float) - 127.5) / 127.5 * 40
    dv = (px[..., 1].astype(float) - 127.5) / 127.5 * 40
    dp = 950.0 + (px[..., 2].astype(float) - 1) * 0.5
    olat = 90.0 - np.arange(361)[:, None] * 0.5 + 0 * np.arange(720)[None, :]
    olon = -180.0 + np.arange(720)[None, :] * 0.5 + 0 * olat
    eu, ev, ep = true_fields(olat, olon)
    e = np.hypot(du - eu, dv - ev)
    check(np.percentile(e, 99) < 0.3, "png: winds decode (99%% within %.2f m/s, max %.2f)" % (np.percentile(e, 99), e.max()))
    pe = np.abs(dp - np.clip(ep, 950, 1076.5))
    check(np.percentile(pe, 99) < 0.4, "png: pressure decodes (99%% within %.2f hPa)" % np.percentile(pe, 99))
    j, i = int((90 - 50) / 0.5), int((10 + 180) / 0.5)
    check(i == 380 and dv[j, i] > 19 and dv[j, i] == dv[j].max() and dv[j, 370] < 15 and dv[j, 390] < 15, "png: 10E jet in column 380 (%.1f m/s)" % dv[j, i])
    check(dp[j, i] == dp[j].min() and dp[j, 370] > dp[j, i] + 5 and dp[j, 390] > dp[j, i] + 5 and abs(dp[j, i] - (1013 - 43 + 10 * np.cos(np.radians(100)))) < 0.6,
          "png: the low at 50N 10E in column 380 (%.1f hPa)" % dp[j, i])
    check(abs(dv[j, 0]) < 0.3 and abs(dv[j, 200]) < 0.3, "png: no jet at 180W or 80W")
    js = int((90 + 30) / 0.5)
    check(abs(du[js, 0] - eu[js, 0]) < 0.3 and abs(du[js, 719] - eu[js, 719]) < 0.3 and du[js, 0] > du[js, 680] + 10,
          "png: date-line blob on both edges (180W %.1f, 179.5E %.1f m/s)" % (du[js, 0], du[js, 719]))
    check(abs(dv[:, :].mean()) < 1 and abs(du[0].std()) < 0.5, "png: north pole row uniform")

    # rows given south->north are flipped back
    state["flip"] = True
    out2 = tempfile.mkdtemp()
    G.build(run, [0], out2, get=get, dec=dec)
    px2 = png_rgba(open(os.path.join(out2, "gwind-2026120112-f00.png"), "rb").read())
    check((px2 == px).all(), "grid given south->north decodes the same")
    state["flip"] = False

    # anything other than GFS's 0.25 degree global grid fails loudly
    for la, lo, what in ((lat[:, :720], lon[:, :720], "half a globe"), (lat, lon - 180.0, "-180..180 longitudes"),
                         (lat[::-1] * 0 + 45, lon, "constant latitudes")):
        try:
            G.check_grid(la, lo)
            check(False, "wrong grid (%s) rejected" % what)
        except ValueError as ex:
            check(True, "wrong grid (%s) rejected: %s" % (what, ex))
    out3 = tempfile.mkdtemp()
    code = G.main(["x", out3], now=now, head=head, get=get,
                  dec=lambda g, tmp: (tu[:, :720], tv[:, :720], lat[:, :720], lon[:, :720], None))
    check(code == 1 and not os.listdir(out3), "a cycle with a bad grid -> exit 1, no files left behind")

    # per-model clean-up on the shared release
    assets = ["manifest.json", "global-manifest.json"]
    assets += ["wind-%s-f%02d.png" % (r, f) for r in ("2026120110", "2026120111", "2026120112") for f in (0, 3)]
    assets += ["gwind-%s-f%02d.png" % (r, f) for r in ("2026113018", "2026120100", "2026120106") for f in (0, 3)]
    dw, dg = K.stale(assets, "wind"), K.stale(assets, "gwind")
    check(dw == ["wind-2026120110-f00.png", "wind-2026120110-f03.png"], "clean-up HRRR: only its oldest run")
    check(dg == ["gwind-2026113018-f00.png", "gwind-2026113018-f03.png"], "clean-up GFS: only its oldest run")
    only_g = [a for a in assets if not a.startswith("wind-")]
    check(K.stale(only_g, "wind") == [] and K.stale(only_g, "gwind") == dg, "clean-up never crosses models")
    check(K.stale(assets[:2] + ["gwind-2026120106-f00.png"], "gwind") == [], "clean-up keeps a lone run")

    if check.fail:
        print(check.fail, "failed"); sys.exit(1)
    print("all GFS wind job checks passed")


if __name__ == "__main__":
    main()
