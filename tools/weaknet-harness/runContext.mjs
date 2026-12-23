import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";

export const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
export const workRoot = path.join(repoRoot, ".weaknet/recovery");
const hash = (value) => createHash("sha256").update(value).digest("hex");
async function fileHashes(directory, output = {}) {
  for (const entry of await fs.readdir(directory, { withFileTypes: true })) {
    if (["node_modules", "__pycache__", ".DS_Store"].includes(entry.name)) continue;
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) await fileHashes(full, output);
    else if (entry.isFile()) output[path.relative(repoRoot, full)] = hash(await fs.readFile(full));
  }
  return output;
}
export async function snapshot() {
  const files = {};
  for (const directory of ["frontend/src", "frontend-dist", "backend", "tools/weaknet-harness"]) await fileHashes(path.join(repoRoot, directory), files);
  for (const file of ["ab_bangumi_monitor.py", "frontend/package-lock.json", "frontend/vite.config.ts", "tools/weaknet_local_env.py"]) files[file] = hash(await fs.readFile(path.join(repoRoot, file)));
  const sorted = Object.fromEntries(Object.entries(files).sort(([a], [b]) => a.localeCompare(b)));
  return { head: execFileSync("git", ["rev-parse", "HEAD"], { cwd: repoRoot, encoding: "utf8" }).trim(), digest: hash(JSON.stringify(sorted)), files: sorted };
}
export async function beginRun(kind) {
  const owner = JSON.parse(await fs.readFile(path.join(workRoot, "owner.json"), "utf8"));
  if (owner.repo !== repoRoot || owner.root !== workRoot || !owner.syntheticOnly) throw new Error("owned synthetic runtime required");
  if (await fs.realpath(workRoot) !== workRoot) throw new Error("runtime symlinks are not allowed");
  const session = JSON.parse(await fs.readFile(path.join(workRoot, "session.json"), "utf8"));
  if (session.base !== `http://127.0.0.1:${owner.port}`) throw new Error("session target differs from owned localhost service");
  // Reject incomplete setup before taking a lock or letting callers read
  // items[0]. A missing catalog must never leak the harness lock.
  if (!Array.isArray(session.items) || !session.items.length || !session.items[0]?.id || !session.cookie || !session.guestCookie) {
    throw new Error("incomplete synthetic session: setup must finish scanning and create both accounts");
  }
  const lockPath = path.join(workRoot, "harness.lock");
  const lock = await fs.open(lockPath, "wx"); // Matrix and stats cannot share mutable state concurrently.
  let closed = false;
  const release = async () => { if (closed) return; closed = true; await lock.close(); await fs.unlink(lockPath); };
  try {
    await lock.writeFile(JSON.stringify({ pid: process.pid, kind, startedAt: new Date().toISOString() }));
    const id = `${kind}-${new Date().toISOString().replace(/[:.]/g, "-")}-${process.pid}`;
    const outDir = path.join(workRoot, "runs", id);
    await fs.mkdir(path.dirname(outDir), { recursive: true });
    await fs.mkdir(outDir, { recursive: false });
    const before = await snapshot();
    // The test build must carry source maps. Verify their embedded source,
    // not just mtimes, against the files this checkout is about to exercise.
    const maps = await Promise.all(Object.keys(before.files).filter((f) => f.startsWith("frontend-dist/") && f.endsWith(".js.map")).map(async (f) => JSON.parse(await fs.readFile(path.join(repoRoot, f), "utf8"))));
    const required = ["App.tsx", "pages/WatchPage.tsx", "lib/playbackPolicy.ts", "lib/hlsRecovery.ts", "lib/hlsRequestGate.ts", "lib/prebufferGate.ts", "lib/offlineProgress.ts", "lib/networkHint.ts", "lib/subtitleMode.ts", "lib/watchRoom.ts", "lib/hlsRuntime.ts", "lib/startupMetadata.ts", "lib/waitingState.ts", "lib/presentationWatchdog.ts", "lib/prepareDeadline.ts"];
    for (const source of required) {
      const expected = await fs.readFile(path.join(repoRoot, "frontend/src", source), "utf8");
      if (!maps.some((map) => map.sources?.some((name, index) => name.replaceAll("\\", "/").endsWith("/src/" + source) && map.sourcesContent?.[index] === expected))) throw new Error(`missing or stale source map for ${source}; rebuild with --sourcemap`);
    }
    // Fetch bytes from the actual service, not just names from the filesystem.
    const rootHtml = await (await fetch(session.base)).text();
    const watchHtml = await (await fetch(session.base + "/watch")).text();
    if (!/rel="modulepreload"[^>]*href="\/assets\/WatchPage-/.test(watchHtml)
      || !/rel="modulepreload"[^>]*href="\/assets\/player-lite-/.test(watchHtml)) {
      throw new Error("watch route missing critical module preloads; rebuild manifest and use current backend");
    }
    const html = rootHtml + watchHtml;
    const assets = [...new Set([...html.matchAll(/(?:src|href)="(\/assets\/[^"?#]+)[^"]*"/g)].map((m) => m[1]))];
    if (!assets.some((url) => url.endsWith(".js"))) throw new Error("no built JS in served HTML");
    const served = {};
    for (const url of assets) {
      const response = await fetch(session.base + url);
      if (!response.ok) throw new Error(`asset HTTP ${response.status}`);
      const digest = hash(Buffer.from(await response.arrayBuffer()));
      if (before.files[`frontend-dist${url}`] !== digest) throw new Error(`server is serving a different build: ${url}`);
      served[url] = digest;
    }
    await fs.writeFile(path.join(outDir, "manifest.json"), JSON.stringify({ id, kind, before, served, runtime: { transcodeReadrate: owner.transcodeReadrate ?? "unknown" } }, null, 2));
    return { id, outDir, session, buildInfo: { sourceDigest: before.digest, served },
      async finish() {
        try {
          const after = await snapshot();
          await fs.writeFile(path.join(outDir, "after.json"), JSON.stringify(after, null, 2));
          if (after.digest !== before.digest) throw new Error("source, script or build changed during run; results invalid");
        } finally { await release(); }
      }, release,
    };
  } catch (error) { await release(); throw error; }
}
