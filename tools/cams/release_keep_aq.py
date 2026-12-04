#!/usr/bin/env python3
"""aq-latest release: which assets to delete (keeps the newest KEEP runs;
never a manifest). usage: gh release view aq-latest --json assets -q '.assets[].name' | release_keep_aq.py [KEEP]"""
import re, sys
pat = re.compile(r"^(?:aqw|aqe|aqm|pol)-(\d{10})(?:-f\d\d)?\.(?:bin|png)$")
keep = int(sys.argv[1]) if len(sys.argv) > 1 else 2
runs = {}
for n in sys.stdin.read().split():
    m = pat.match(n)
    if m: runs.setdefault(m.group(1), []).append(n)
for r in sorted(runs)[:-keep] if keep > 0 else sorted(runs):
    for n in sorted(runs[r]): print(n)
