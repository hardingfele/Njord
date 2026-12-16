/* Njord data jobs on Cloudflare Containers (2026-12).
 *
 * Each cron starts one container instance per job (named after the job, so pop
 * never waits on sky and a job never runs twice at once). The container runs
 * cloud/run_job.py, which fetches the source data, publishes to R2 and exits.
 *
 * Secrets (wrangler secret put, done by .github/workflows/cloudflare.yml):
 *   R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, ADS_KEY (Copernicus)
 * Manual run: GET /run?job=sky with header "Authorization: Bearer <RUN_TOKEN>". */
// DataJob/getContainer: the legacy app, kept until DataJobV2 is proven (see below)
import { Container, getContainer } from "@cloudflare/containers";
import { DurableObject } from "cloudflare:workers";

interface Env {
  DATA_JOB: DurableObjectNamespace<DataJob>;
  JOBS: DurableObjectNamespace<DataJobV2>;
  R2_BUCKET: string;
  R2_ACCOUNT_ID: string;
  R2_ACCESS_KEY_ID: string;
  R2_SECRET_ACCESS_KEY: string;
  ADS_KEY: string;
  RUN_TOKEN?: string;
  PAUSED?: string;        // "1" stops every job (set as a var in the dashboard)
}

const SCHEDULE: Record<string, string> = {
  "*/10 * * * *": "sky",
  "55 * * * *": "wind",   // was :25 - a run behind (see wrangler.jsonc)
  "23 9-11,21-23 * * *": "pop",   // three tries: the ECMWF run isn't always complete at :23 of the first hour
  "41 10,14 * * *": "cams",
};
const JOBS = new Set(Object.values(SCHEDULE));

export class DataJob extends Container<Env> {
  // The job ends by itself; this is only the safety stop. pop can run past the
  // cron's 15-minute window, and the container keeps going after it.
  sleepAfter = "90m";
  enableInternet = true;

  override onStart() { console.log(`job ${this.ctx.id.name ?? ""} started`); }
  override onStop(p: { exitCode: number; reason: string }) {
    console.log(`job stopped: exit ${p.exitCode} (${p.reason})`);
  }
  override onError(e: unknown) { console.error("job error", e); throw e; }

  // Called over RPC from the Worker: only plain values may cross (the Env holds the
  // Durable Object binding, which can't be serialized), so the job reads this.env.
  async runJob(job: string): Promise<string> {
    const env = this.env;
    const st = await this.getState();
    if (st.status === "running" || st.status === "healthy") return `${job}: still running, skipped`;
    await this.start({
      envVars: {
        JOB: job,
        R2_BUCKET: env.R2_BUCKET,
        R2_ACCOUNT_ID: env.R2_ACCOUNT_ID,
        R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID,
        R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY,
        ADS_KEY: env.ADS_KEY ?? "",
      },
      entrypoint: ["python", "cloud/run_job.py", job],
    });
    return `${job}: started`;
  }
}

/* 2026-12-11: the same job on Cloudflare's current container setup (the "durable_object"
 * scheduling policy). DataJob above uses the Container helper class on the "default"
 * policy, which Cloudflare now calls legacy; an existing app can't switch policy, so
 * this is a new class/app and DataJob stays declared (unused) until this one is proven,
 * then both its app and class get removed. */
const JOB_TIMEOUT_MS = 90 * 60 * 1000;   // safety stop; pop is ~15 min, the rest seconds-minutes

export class DataJobV2 extends DurableObject<Env> {
  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    const c = ctx.container;
    // a restarted object (e.g. after a deploy) loses the timeout: set it again
    if (c?.running) {
      void ctx.blockConcurrencyWhile(() => c.setInactivityTimeout(JOB_TIMEOUT_MS));
      this.watch();
    }
  }

  private watch() {
    const c = this.ctx.container!;
    this.ctx.waitUntil(c.monitor()
      .then(() => console.log(`job ${this.ctx.id.name ?? ""} exited`))
      .catch((e: unknown) => console.error(`job ${this.ctx.id.name ?? ""} failed`, String(e))));
  }

  async runJob(job: string): Promise<string> {
    const c = this.ctx.container;
    if (!c) throw new Error("no container configured");
    if (c.running) return `${job}: still running, skipped`;
    const env = this.env;
    c.start({
      image: c.images.jobs,
      instance: "standard-1",        // 1/2 vCPU, 4 GiB: cams peaks at 2.2 GB
      enableInternet: true,          // NOAA, ECMWF, Copernicus, R2 - start() is off by default
      entrypoint: ["python", "cloud/run_job.py", job],
      env: {
        JOB: job,
        R2_BUCKET: env.R2_BUCKET,
        R2_ACCOUNT_ID: env.R2_ACCOUNT_ID,
        R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID,
        R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY,
        ADS_KEY: env.ADS_KEY ?? "",
      },
    });
    // the job keeps running after this call returns, until it exits (or the safety stop)
    await c.setInactivityTimeout(JOB_TIMEOUT_MS);
    this.watch();
    return `${job}: started`;
  }
}

async function launch(job: string, env: Env): Promise<string> {
  if (env.PAUSED === "1") return `${job}: paused`;
  // one object (and so at most one container) per job, by name
  return env.JOBS.getByName(job).runJob(job);
}

export default {
  async scheduled(ctl: ScheduledController, env: Env, ctx: ExecutionContext) {
    const job = SCHEDULE[ctl.cron];
    if (!job) { console.warn("unknown cron", ctl.cron); return; }
    console.log(await launch(job, env));
  },

  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    if (url.pathname !== "/run") return new Response("Njord data jobs\n");
    if (!env.RUN_TOKEN || req.headers.get("Authorization") !== `Bearer ${env.RUN_TOKEN}`)
      return new Response("forbidden\n", { status: 403 });
    const job = url.searchParams.get("job") ?? "";
    if (!JOBS.has(job)) return new Response("unknown job\n", { status: 400 });
    return new Response((await launch(job, env)) + "\n");
  },
};
