#!/usr/bin/env python3
"""Njord Weather wind data (build 64): which release assets to delete.

The wind-latest release holds two models side by side:
  wind-YYYYMMDDHH-fFF.png  + manifest.json         (NOAA HRRR, lower 48)
  gwind-YYYYMMDDHH-fFF.png + global-manifest.json  (NOAA GFS, worldwide)
  rad-YYYYMMDDHH-fFF.png   + radar-manifest.json   (NOAA HRRR forecast radar)
Each model keeps its newest KEEP runs (apps may still hold the manifest
before); this only ever names hour files of the one model asked for, never
the other model's files and never a manifest.

usage: gh release view TAG --json assets -q '.assets[].name' | release_keep.py PREFIX [KEEP]
  prints the asset names to delete, one per line.
"""
import re
import sys


def stale(names, prefix, keep=2):
    pat = re.compile(r"^%s-(\d{10})-f\d\d\.png$" % re.escape(prefix))
    runs = {}
    for n in names:
        m = pat.match(n.strip())
        if m:
            runs.setdefault(m.group(1), []).append(n.strip())
    keep_runs = set(sorted(runs)[-keep:]) if keep > 0 else set()
    return sorted(n for r, ns in runs.items() if r not in keep_runs for n in ns)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("wind", "gwind", "rad"):
        sys.exit(__doc__)
    keep = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    for n in stale(sys.stdin.read().split(), sys.argv[1], keep):
        print(n)
