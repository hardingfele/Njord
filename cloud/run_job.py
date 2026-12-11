#!/usr/bin/env python3
"""Njord data jobs on Cloudflare Containers (2026-12, moving off GitHub Actions).

Does what each GitHub workflow does, but publishes to Cloudflare R2 instead of a
GitHub release: find what's published, run the job (skipping a run that's already
out), upload the data files, then the manifest (so a reader never sees a manifest
whose files aren't there yet), then delete old runs with the same keep scripts the
workflows use. R2 keys mirror the release asset names: "<tag>/<name>", e.g.
"sky-latest/sky-202612111706.bin", so the relay only changes its base address.

usage: run_job.py JOB          JOB = sky | pop | cams | wind
env:   R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET; ADS_KEY (cams)
exit:  0 published or nothing new, 1 failed
"""
import fnmatch
import glob
import json
import os
import shutil
import subprocess
import sys
import time

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")


def run_tag(m):
    """'2026-12-11T06:00...' -> '2026121106' (the workflows' --skip-run format)."""
    r = m.get("run", "")
    return r[0:4] + r[5:7] + r[8:10] + r[11:13] if len(r) >= 13 else None


# One entry per output a job publishes. A job (wind) can have several; each is
# fetched and published on its own, as in the workflow, so one failing source
# doesn't hold back the others.
JOBS = {
    "sky": {"tag": "sky-latest", "parts": [
        {"cmd": ["sky/goes_sky.py"], "tests": ["sky/test_goes_sky.py"], "manifest": "sky-manifest.json", "skip_flag": "--skip-scan",
         "skip": lambda m: m.get("file", "")[4:16] or None, "files": ["*.bin"], "keep": ["sky/release_keep_sky.py", "3"]}]},
    "pop": {"tag": "pop-latest", "parts": [
        {"cmd": ["pop/ecmwf_pop.py"], "tests": ["pop/test_ecmwf_pop.py"], "manifest": "pop-manifest.json",
         "skip": run_tag, "files": ["*.bin"], "keep": ["pop/release_keep_pop.py"]}]},
    "cams": {"tag": "aq-latest", "parts": [
        {"cmd": ["cams/cams_aq.py"], "tests": ["cams/test_cams_aq.py"], "manifest": "aq-manifest.json",
         "skip": run_tag, "files": ["*.bin", "*.png"], "keep": ["cams/release_keep_aq.py"]}]},
    "wind": {"tag": "wind-latest", "parts": [
        {"cmd": ["wind/hrrr_wind.py"], "tests": ["wind/test_hrrr_wind.py"], "manifest": "manifest.json",
         "skip": run_tag, "files": ["wind-*.png"], "keep": ["wind/release_keep.py", "wind"]},
        {"cmd": ["wind/gfs_wind.py"], "tests": ["wind/test_gfs_wind.py"], "manifest": "global-manifest.json",
         "skip": run_tag, "files": ["gwind-*.png"], "keep": ["wind/release_keep.py", "gwind"]},
        {"cmd": ["wind/hrrr_radar.py"], "tests": ["wind/test_hrrr_radar.py"], "manifest": "radar-manifest.json",
         "skip": run_tag, "files": ["rad-*.png"], "keep": ["wind/release_keep.py", "rad"]}]},
}

TYPES = {".json": "application/json", ".png": "image/png", ".bin": "application/octet-stream"}


def r2():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
                        region_name="auto", config=Config(retries={"max_attempts": 5, "mode": "standard"}))


def py(script, *args, **kw):
    return subprocess.run([sys.executable, os.path.join(TOOLS, script), *args], **kw)


def published(s3, bucket, key):
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception:
        return None


def names_under(s3, bucket, tag):
    out, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": tag + "/"}
        if token:
            kw["ContinuationToken"] = token
        r = s3.list_objects_v2(**kw)
        out += [o["Key"][len(tag) + 1:] for o in r.get("Contents", [])]
        if not r.get("IsTruncated"):
            return out
        token = r["NextContinuationToken"]


def put(s3, bucket, key, path):
    ext = os.path.splitext(path)[1]
    # manifests change every run: short cache; data files are new names every run
    cc = "public, max-age=60" if ext == ".json" else "public, max-age=86400"
    with open(path, "rb") as f:
        s3.put_object(Bucket=bucket, Key=key, Body=f, ContentType=TYPES.get(ext, "application/octet-stream"), CacheControl=cc)


def part(s3, bucket, tag, p, work):
    name = p["cmd"][0].split("/")[-1]
    for t in p["tests"]:
        if py(t).returncode != 0:
            print(f"[{name}] self-test {t} failed - skipped, the last data stays")
            return False
    m = published(s3, bucket, f"{tag}/{p['manifest']}")
    skip = p["skip"](m) if m else None
    print(f"[{name}] published: {skip or 'none'}")
    out = os.path.join(work, name.replace(".py", ""))
    shutil.rmtree(out, ignore_errors=True)
    t0 = time.time()
    code = py(p["cmd"][0], out, *([p.get("skip_flag", "--skip-run"), skip] if skip else []), *p["cmd"][1:]).returncode
    print(f"[{name}] exit {code} after {time.time() - t0:.0f} s")
    if code == 3:
        return True                       # nothing new
    if code != 0:
        return False                      # the last published data stays
    shutil.rmtree(os.path.join(out, "_work"), ignore_errors=True)
    files = sorted(f for pat in p["files"] for f in glob.glob(os.path.join(out, pat)))
    for f in files:
        put(s3, bucket, f"{tag}/{os.path.basename(f)}", f)
    put(s3, bucket, f"{tag}/{p['manifest']}", os.path.join(out, p["manifest"]))
    print(f"[{name}] uploaded {len(files)} files + {p['manifest']}")
    # old runs: the workflows' own keep scripts decide (they never name a manifest)
    have = names_under(s3, bucket, tag)
    gone = py(p["keep"][0], *p["keep"][1:], input="\n".join(have), capture_output=True, text=True).stdout.split()
    for n in gone:
        s3.delete_object(Bucket=bucket, Key=f"{tag}/{n}")
    if gone:
        print(f"[{name}] removed {len(gone)} old files")
    return True


def main(argv):
    job = argv[1] if len(argv) > 1 else os.environ.get("JOB", "")
    if job not in JOBS:
        print(__doc__)
        return 1
    s3, bucket = r2(), os.environ["R2_BUCKET"]
    work = os.environ.get("WORK_DIR", "/tmp/njord")
    os.makedirs(work, exist_ok=True)
    ok = [part(s3, bucket, JOBS[job]["tag"], p, work) for p in JOBS[job]["parts"]]
    print(f"{job}: {'done' if all(ok) else 'some parts failed'}")
    return 0 if any(ok) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
