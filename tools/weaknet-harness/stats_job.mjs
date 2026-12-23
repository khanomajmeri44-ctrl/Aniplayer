// A detached supervisor records the exact child exit independently of terminal timeouts.
import fs from "node:fs/promises";
import { openSync, closeSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";
import { repoRoot, workRoot, snapshot } from "./runContext.mjs";

const jobsRoot = path.join(workRoot, "jobs");
const self = fileURLToPath(import.meta.url);
const [action, id] = process.argv.slice(2);
const validId = (value) => /^stats-\d+-\d+$/.test(value || "");
const readJob = async (job) => JSON.parse(await fs.readFile(path.join(job, "status.json"), "utf8"));
async function writeJob(job, status) {
  await fs.writeFile(path.join(job, "status.tmp"), JSON.stringify(status, null, 2));
  await fs.rename(path.join(job, "status.tmp"), path.join(job, "status.json"));
}
if (action === "status" && validId(id)) {
  console.log(JSON.stringify(await readJob(path.join(jobsRoot, id)), null, 2));
} else if (action === "start") {
  const owner = JSON.parse(await fs.readFile(path.join(workRoot, "owner.json"), "utf8"));
  if (owner.repo !== repoRoot || owner.root !== workRoot || !owner.syntheticOnly || await fs.realpath(workRoot) !== workRoot) throw new Error("owned synthetic runtime required");
  await fs.access(path.join(workRoot, "server.pid"));
  await fs.mkdir(jobsRoot, { recursive: true });
  const jobId = `stats-${Date.now()}-${process.pid}`;
  const job = path.join(jobsRoot, jobId);
  await fs.mkdir(job);
  await writeJob(job, { jobId, state: "queued", selectedKinds: process.env.WEAKNET_KINDS ?? "all", profiles: process.env.WEAKNET_PROFILES ?? "all", samples: process.env.WEAKNET_SAMPLES ?? "20" });
  const supervisor = spawn(process.execPath, [self, "worker", jobId], { cwd: repoRoot, env: process.env, detached: true, stdio: "ignore" });
  await new Promise((resolve, reject) => { supervisor.once("spawn", resolve); supervisor.once("error", reject); });
  supervisor.unref();
  console.log(JSON.stringify({ jobId, supervisorPid: supervisor.pid, statusCommand: `node stats_job.mjs status ${jobId}`, directory: job }));
} else if (action === "worker" && validId(id)) {
  const job = path.join(jobsRoot, id);
  const status = await readJob(job);
  const log = openSync(path.join(job, "stdout.log"), "a");
  const child = spawn(process.execPath, [path.join(path.dirname(self), "stats.mjs")], {
    cwd: path.dirname(self), env: { ...process.env, DEBUG: "pw:browser" }, stdio: ["ignore", log, log],
  });
  closeSync(log);
  const completion = new Promise((resolve) => {
    child.once("error", (error) => resolve({ code: null, signal: null, error: String(error) }));
    child.once("exit", (code, signal) => resolve({ code, signal }));
  });
  Object.assign(status, { state: "running", supervisorPid: process.pid, childPid: child.pid, startedAt: new Date().toISOString() });
  await writeJob(job, status);
  const result = await completion;
  Object.assign(status, { state: "exited", ...result, endedAt: new Date().toISOString() });
  try {
    const runs = await fs.readdir(path.join(workRoot, "runs"));
    const runId = runs.find((name) => name.startsWith("stats-") && name.endsWith(`-${child.pid}`));
    status.runId = runId ?? null;
    if (runId) {
      const directory = path.join(workRoot, "runs", runId);
      const before = JSON.parse(await fs.readFile(path.join(directory, "manifest.json"), "utf8"));
      const after = await snapshot();
      // Explicitly a supervisor observation; never forge the child's after.json.
      await fs.writeFile(path.join(job, "observer-after.json"), JSON.stringify(after, null, 2));
      status.observerDigestMatches = before.before.digest === after.digest;
    }
  } catch (error) { status.observerError = String(error); }
  await writeJob(job, status);
} else {
  throw new Error("usage: node stats_job.mjs start | status <job-id>");
}
