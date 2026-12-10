#!/usr/bin/env python3
"""sky-latest release: which assets to delete (keeps the newest KEEP scans;
never the manifest). usage: gh release view sky-latest --json assets -q '.assets[].name' | release_keep_sky.py [KEEP]"""
import re, sys
pat = re.compile(r"^sky-(\d{12})\.bin$")
keep = int(sys.argv[1]) if len(sys.argv) > 1 else 3
scans = sorted(m.group(1) for n in sys.stdin.read().split() if (m := pat.match(n)))
for s in (scans[:-keep] if keep > 0 else scans):
    print(f"sky-{s}.bin")
