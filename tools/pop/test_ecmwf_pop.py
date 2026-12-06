#!/usr/bin/env python3
"""Self-test for ecmwf_pop.py - no network, no eccodes. Run in the workflow
before anything is fetched, and locally: python tools/pop/test_ecmwf_pop.py"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecmwf_pop as E  # noqa: E402


def test_pop_window():
    # 4 members, 3 cells (accumulated mm since the run started)
    prev = np.array([[0, 1.0, 5], [0, 1.0, 5], [0, 1.0, 5], [0, 1.0, 5]], dtype=np.float32)
    cur = np.array([[0.30, 1.0, 5.1], [0.24, 1.3, 5.0], [0.0, 1.25, 5.3], [1.0, 1.0, np.nan]], dtype=np.float32)
    w = E.pop_window(prev, cur)
    # cell 0: 0.30 and 1.0 wet, 0.24 just under -> 2/4 = 50
    # cell 1: +0.3 and +0.25 (exactly the threshold) wet -> 2/4 = 50
    # cell 2: +0.1, 0, +0.3 and one missing member -> 1/3 = 33
    assert list(w) == [50, 50, 33], list(w)
    allnan = np.full((3, 2), np.nan, dtype=np.float32)
    assert list(E.pop_window(allnan, allnan)) == [255, 255]
    # all members wet / all dry
    assert list(E.pop_window(np.zeros((51, 1)), np.full((51, 1), 2.0))) == [100]
    assert list(E.pop_window(np.zeros((51, 1)), np.zeros((51, 1)))) == [0]
    # 1 of 51 -> 2 % (rounded), 50 of 51 -> 98 %
    c = np.zeros((51, 1)); c[0] = 1
    assert list(E.pop_window(np.zeros((51, 1)), c)) == [2]
    c = np.ones((51, 1)); c[0] = 0
    assert list(E.pop_window(np.zeros((51, 1)), c)) == [98]


def test_grid():
    ni, nj = E.NX, E.NY
    # a field whose value is its longitude, on a grid starting at 0E (rows N->S)
    lon0 = np.arange(ni) * E.RES
    vals = np.tile(lon0, nj)
    a = E.to_standard_grid(vals, ni, nj, 90.0, 0.0, 0)
    assert a[0, 0] == 180.0, a[0, 0]                         # column 0 = 180W = 180E
    assert a[0, ni // 2] == 0.0                              # column 720 = 0E
    # starting at 180W already: unchanged
    lonw = (np.arange(ni) * E.RES) - 180
    a = E.to_standard_grid(np.tile(lonw, nj), ni, nj, 90.0, -180.0, 0)
    assert a[0, 0] == -180 and a[0, -1] == 179.75
    # rows south->north get flipped: value = latitude
    lat_sn = -90 + np.arange(nj) * E.RES
    vals = np.repeat(lat_sn, ni)
    a = E.to_standard_grid(vals, ni, nj, -90.0, -180.0, 1)
    assert a[0, 0] == 90 and a[-1, 0] == -90
    try:
        E.to_standard_grid(np.zeros(10 * 10), 10, 10, 90, 0, 0); raise AssertionError("bad grid accepted")
    except ValueError:
        pass


def test_cell_major_and_lookup():
    T = 4
    w = np.zeros((T, E.NY, E.NX), dtype=np.uint8)
    # Cologne 50.94N 6.96E; Willmar 45.12N 95.04W; date line 0N 179.9E
    spots = {"Cologne": (50.94, 6.96), "Willmar": (45.12, -95.04), "dateline": (0.0, 179.9), "south pole": (-90, 0)}
    rc = {}
    for k, (la, lo) in enumerate(spots.values()):
        r = round((90 - la) / E.RES); c = round((lo + 180) / E.RES) % E.NX
        rc[k] = (r, c)
        w[:, r, c] = [10 * (k + 1) + t for t in range(T)]
    b = E.cell_major(w)
    assert len(b) == E.NY * E.NX * T
    for k, (r, c) in rc.items():
        off = (r * E.NX + c) * T                              # exactly what the relay reads
        assert list(b[off:off + T]) == [10 * (k + 1) + t for t in range(T)], k


def test_steps():
    assert E.STEPS[0] == 0 and E.STEPS[-1] == 240
    d = np.diff(E.STEPS)
    assert set(d[:48]) == {3} and set(d[48:]) == {6}, d
    assert len(E.STEPS) - 1 == 64


def test_index_ranges():
    lines = [
        '{"type": "cf", "number": "0", "param": "tp", "_offset": 0, "_length": 100}',
        '{"type": "cf", "number": "0", "param": "2t", "_offset": 100, "_length": 50}',
        '{"type": "pf", "number": "1", "param": "tp", "_offset": 150, "_length": 100}',
        '{"type": "pf", "number": "2", "param": "tp", "_offset": 250, "_length": 100}',
        '{"type": "em", "param": "tp", "_offset": 350, "_length": 100}',
        '{"type": "pf", "number": "3", "param": "tp", "_offset": 600, "_length": 10}', ""]
    r, n = E.tp_ranges("\n".join(lines))
    assert n == 4 and r == [(0, 99), (150, 349), (600, 609)], (n, r)
    import datetime as dt
    u = E.step_url("https://x", dt.datetime(2026, 12, 6, 12), 144, "index")
    assert u == "https://x/20261206/12z/ifs/0p25/enfo/20261206120000-144h-enfo-ef.index", u


def test_main_offline(tmp="/tmp/poptest"):
    """The whole job with downloads faked: member 7 missing at one step, step 0 absent."""
    import datetime as dt, json, shutil
    shutil.rmtree(tmp, ignore_errors=True)
    run = dt.datetime(2026, 12, 6, 12)
    E.newest_run = lambda now=None: run
    def fake_fetch(r, s, path, log=print):
        if s == 0: raise IOError("no tp at step 0")
        open(path, "w").write(str(s)); return 50
    E.fetch_step = fake_fetch
    def fake_read(path):
        s = int(open(path).read())
        # member k has accumulated k*0.01*s mm everywhere: wet in a window when k*0.01*dt >= 0.25
        return {k: np.full(E.NY * E.NX, k * 0.01 * s, dtype=np.float32) for k in range(1, 51) if not (k == 7 and s == 30)}
    E.read_members = fake_read
    assert E.main(["x", tmp]) == 0
    m = json.load(open(tmp + "/pop-manifest.json"))
    assert len(m["windows"]) == 64 and m["windows"][0] == {"start": "2026-12-06T12:00Z", "end": "2026-12-06T15:00Z"}
    b = open(tmp + "/" + m["file"], "rb").read()
    assert len(b) == E.NY * E.NX * 64
    v = list(b[:64])
    # 3-h windows: wet when k*0.03 >= 0.25 -> k >= 9 -> 42 of 50 = 84 %; 6-h: k >= 5 -> 46/50 = 92 %
    assert v[0] == 84 and v[48] == 92, v
    # windows touching step 30 (27->30, 30->33) drop dry member 7: 42 wet of 49 = 86 %
    assert v[9] == 86 and v[10] == 86 and v[8] == 84 and v[11] == 84, v[8:12]
    assert m["members"] == 49


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
    print("all ecmwf_pop self-tests passed")
