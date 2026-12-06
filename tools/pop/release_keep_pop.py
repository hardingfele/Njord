#!/usr/bin/env python3
"""pop-latest release: which assets to delete (keeps the newest KEEP runs;
never the manifest). usage: gh release view pop-latest --json assets -q '.assets[].name' | release_keep_pop.py [KEEP]"""
import re, sys
pat = re.compile(r"^pop-(\d{10})\.bin$")
keep = int(sys.argv[1]) if len(sys.argv) > 1 else 2
runs = sorted(m.group(1) for n in sys.stdin.read().split() if (m := pat.match(n)))
for r in (runs[:-keep] if keep > 0 else runs):
    print(f"pop-{r}.bin")
