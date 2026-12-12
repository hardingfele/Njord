#!/usr/bin/env python3
"""Self-test for goes_sky.py (no network). Run by sky.yml before each run."""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goes_sky as g

EAST = {"h": 35786023.0, "r_eq": 6378137.0, "r_pol": 6356752.31414, "lon_0": -75.0}

# 1. the GOES-R PUG's worked example (Vol. 3, 4.2.8.1): 33.846162N 84.690932W -> x -0.024052, y 0.095340 rad
x, y = g.latlon_to_xy(33.846162, -84.690932, EAST)
assert abs(x - -0.024052) < 2e-6 and abs(y - 0.095340) < 2e-6, (x, y)

# 2. the far side of the Earth can't be seen
assert g.latlon_to_xy(45.0, 105.0, EAST) is None

# 3. pixel lookup with a CONUS-like grid (values from the 2026-12-10 probe)
m = {"proj": EAST, "ny": 300, "nx": 500, "x_offset": -0.10122, "x_scale": 0.00028, "y_offset": 0.1281, "y_scale": -0.00028}
r, c = g.latlon_to_rc(45.12, -95.04, m)       # Willmar
assert 0 <= r < 300 and 0 <= c < 500, (r, c)
assert g.latlon_to_rc(69.65, 18.96, m) is None
assert g.latlon_to_rc(-33.9, 18.4, m) is None   # Cape Town: outside the CONUS sector
# north is up: Duluth is above Willmar, Denver to the left of it
assert g.latlon_to_rc(46.79, -92.10, m)[0] < r
assert g.latlon_to_rc(39.74, -104.99, m)[1] < c

# 4. scan time from a file name
assert g.scan_of("ABI-L2-CCLC/2026/344/02/OR_ABI-L2-CCLC-M6_G19_s20263440231173_e2026_c2026.nc") == "202612100231"
assert g.scan_of("OR_ABI-L2-CCLC-M6_G19_s20260010000000_e.nc") == "202601010000"

# 5. 3x3 mean ignores missing pixels; all-missing stays missing
a = np.array([[0, 100, np.nan], [100, np.nan, np.nan], [np.nan, np.nan, np.nan]], dtype=np.float32)
am = g.area_mean(a)
assert abs(am[0, 0] - 200 / 3) < 1e-4, am      # 0, 100, 100 (the NaN is left out)
assert math.isnan(am[2, 2]), am                 # its whole 3x3 is missing
assert math.isnan(g.area_mean(np.full((3, 3), np.nan, dtype=np.float32))[1, 1])

# 6. pack: BPC (9) bytes per pixel, row-major, 255 for no data
tcf = np.array([[0.0, 0.5], [1.0, np.nan]], dtype=np.float32)
cf = np.full((5, 2, 2), np.nan, dtype=np.float32)
cf[4] = [[0, 50], [100, np.nan]]
dqf = np.array([[0, 1], [2, 255]], dtype=np.int16)
b = g.pack(tcf, cf, dqf)
assert len(b) == 2 * 2 * g.BPC
px = [list(b[i * g.BPC:(i + 1) * g.BPC]) for i in range(4)]
assert px[0][0] == 0 and px[1][0] == 50 and px[2][0] == 100 and px[3][0] == 255, px
assert px[0][1] == 50 and px[3][1] == 50, px                  # 3x3 mean of 0, 50, 100
assert px[0][2] == 255 and px[0][6] == 50, px                 # cf1 all missing; cf5 mean of 0, 50, 100
assert [p[7] for p in px] == [0, 1, 2, 255], px

# 7. no TCF but layers -> total is the largest layer, flagged with +128
tcf = np.array([[np.nan, 0.2]], dtype=np.float32)
cf = np.full((5, 1, 2), np.nan, dtype=np.float32); cf[3] = [[72, 10]]; cf[4] = [[44, 10]]
b = g.pack(tcf, cf, np.array([[1, 0]], dtype=np.int16))
assert b[0] == 72 and b[7] == 129 and b[8] == 255 and b[9] == 20 and b[16] == 0, list(b)

print("goes_sky self-test OK")

# 6. (2026-12-11) bad pixels from the Clear Sky Mask: a 1x3 CCL grid over a 5x15 mask
acm = np.zeros((5, 15), dtype=np.int16)            # cell 0: all clear
acm[:, 5:10] = 3                                    # cell 1: all cloudy
acm[:, 10:15] = np.array([0, 3, 0, 3, 0])[:, None]  # cell 2: mixed (40% cloudy) -> stays bad
share = g.mask_cloudy_share(acm, (1, 3))
assert np.allclose(share, [[0, 1, 0.4]]), share
tcf = np.array([[0.0, 0.0, 0.0]], dtype=np.float32)
cf = np.full((5, 1, 3), 7.0, dtype=np.float32)
dqf = np.array([[2, 2, 2]], dtype=np.int16)
t2, c2, q2, n = g.fill_bad_from_mask(tcf, cf, dqf, share)
assert n == 2 and q2.tolist() == [[1, 1, 2]], q2
assert t2.tolist() == [[0.0, 1.0, 0.0]] and c2[:, 0, 0].tolist() == [0] * 5 and c2[:, 0, 1].tolist() == [7] * 5
# a good pixel is never touched, and no mask changes nothing
t3, _, q3, n3 = g.fill_bad_from_mask(tcf, cf, np.array([[0, 0, 0]], dtype=np.int16), share)
assert n3 == 0 and q3.tolist() == [[0, 0, 0]]
assert g.fill_bad_from_mask(tcf, cf, dqf, None)[3] == 0
# too few valid 2-km pixels -> no answer
bad = np.full((5, 5), 255, dtype=np.int16); bad[0, :] = 0
assert math.isnan(g.mask_cloudy_share(bad, (1, 1))[0, 0])
print("clear sky mask fill OK")

# 8. build 72 (Dec 12): cloud thickness - median of the cloudy 2-km pixels per cell, then 3x3 mean x5
cod = np.full((15, 15), np.nan, dtype=np.float32)
cod[0:5, 0:5] = 20.0                      # cell (0,0): thick deck
cod[5:10, 5:10] = np.nan; cod[5, 5:9] = 1.0   # cell (1,1): only 4 cloudy pixels -> no value
cells = g.cod_cells(cod, (3, 3))
assert cells[0, 0] == 20.0 and np.isnan(cells[1, 1]), cells
b = g.cod_byte(cells)
assert b[0, 0] == 100 and b[2, 2] == g.MISSING, b   # (0,0): only itself in its 3x3 has a value
# pack carries 9 bytes per cell; without thickness the 9th is "no data"
p = g.pack(np.zeros((3, 3), np.float32), np.zeros((5, 3, 3), np.float32), np.zeros((3, 3), np.int16))
assert len(p) == 9 * 9 and p[8] == g.MISSING
p = g.pack(np.zeros((3, 3), np.float32), np.zeros((5, 3, 3), np.float32), np.zeros((3, 3), np.int16), b)
assert p[8] == 100
print("cloud thickness ok")
