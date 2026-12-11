# Njord data jobs (pop, cams, wind, sky) for Cloudflare Containers - moving off GitHub Actions.
# One image; the Worker (cloud/worker) starts it with JOB=<name> on each job's schedule.
# Build context is the repo root (wrangler.jsonc: image_build_context "../..").
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install numpy netCDF4 "eccodes>=2.37" pygrib "cdsapi>=0.7.4" xarray pillow boto3
WORKDIR /app
COPY tools/ tools/
# cams draws the coastline mask from the web app's land outline
COPY land.json land.json
COPY cloud/run_job.py cloud/run_job.py
# self-tests at build time: a broken tool never ships
RUN python tools/sky/test_goes_sky.py && python tools/pop/test_ecmwf_pop.py && python tools/cams/test_cams_aq.py \
 && python tools/wind/test_hrrr_wind.py && python -c "import eccodes, pygrib, boto3; print('imports OK')"
ENTRYPOINT ["python", "cloud/run_job.py"]
