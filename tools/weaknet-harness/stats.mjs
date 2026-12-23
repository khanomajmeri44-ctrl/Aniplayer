// Statistics with owned runtime, isolated contexts, immutable samples and strict recovery.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { statsReport, statsKinds } from "./statsReport.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("stats");
const { base, cookie, items } = run.session;
const bangumiId = items[0].id;
const N = Number(process.env.WEAKNET_SAMPLES || 20);
if (!Number.isInteger(N) || N < 1) { await run.release(); throw new Error("invalid WEAKNET_SAMPLES"); }
const availableProfiles = [{ id: "3M", mbps: 3, latency: 80 }, { id: "1.5M", mbps: 1.5, latency: 120 }, { id: "0.8M", mbps: 0.8, latency: 180 }];
const profileIds = [...new Set(process.env.WEAKNET_PROFILES?.split(",") ?? availableProfiles.map((p) => p.id))];
if (!profileIds.length || profileIds.some((id) => !availableProfiles.some((p) => p.id === id))) { await run.release(); throw new Error("invalid WEAKNET_PROFILES"); }
const profiles = availableProfiles.filter((p) => profileIds.includes(p.id));
const rows = [];
const allKinds = statsKinds;
const selectedKinds = [...new Set(process.env.WEAKNET_KINDS?.split(",") ?? allKinds)];
if (!selectedKinds.length || selectedKinds.some((kind) => !allKinds.includes(kind))) { await run.release(); throw new Error("invalid WEAKNET_KINDS"); }
const lifecyclePath = path.join(run.outDir, "lifecycle.jsonl");
let lifecycleWrites = Promise.resolve();
function lifecycle(event) {
  lifecycleWrites = lifecycleWrites.then(() => fs.appendFile(lifecyclePath, JSON.stringify({ at: Date.now(), ...event }) + "\n"));
}

async function request(url, init = {}) {
  const response = await fetch(base + url, { ...init, signal: AbortSignal.timeout(15_000), headers: { "Content-Type": "application/json", Cookie: `ab_monitor_session=${cookie}`, ...init.headers } });
  const body = await response.json();
  if (!response.ok || body.ok === false) throw new Error(`HTTP ${response.status} ${url}`);
  return body;
}
let runFailure = null;
async function checkpoint(finalized = false) {
  const report = statsReport(rows, N, selectedKinds, { runId: run.id, profileIds, finalized, runFailure });
  const target = path.join(run.outDir, "stats-report.json");
  await fs.writeFile(target + ".tmp", JSON.stringify(report, null, 2));
  await fs.rename(target + ".tmp", target);
  return report;
}
async function record(row) {
  rows.push(row);
  await fs.appendFile(path.join(run.outDir, "samples.jsonl"), JSON.stringify(row) + "\n");
  await checkpoint();
  console.log(`${row.ok ? "PASS" : "FAIL"} ${row.kind} ${row.profile || ""} #${row.sample || 1}`);
}
const chrome = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
async function withPage(profile, action, episode = 4, mode = "auto") {
  let browser, page, heartbeat;
  const errors = [], lifecycleEvents = [];
  let expectedClose = false, lastState = null, phase = "setup";
  const note = (kind, detail) => { const row = { kind, detail, at: Date.now(), expectedClose, phase, profile: profile.id }; lifecycleEvents.push(row); lifecycle(row); };
  try {
    await request("/api/v1/watch-progress", { method: "PUT", body: JSON.stringify({ bangumi_id: bangumiId, episode, file: 0, position: 0, duration: 0, revision: Date.now() }) });
    const { user } = await request("/api/v1/auth/state");
    browser = await chromium.launch({ headless: true, executablePath: chrome, args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] });
    browser.on("disconnected", () => note("browser-disconnected"));
    const context = await browser.newContext();
    context.on("close", () => note("context-close"));
    await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
    await context.addInitScript(({ userId, mode }) => {
      localStorage.setItem(`ab-player-mode:${userId}`, mode);
      // Observe presentation before React mounts. A seek does not count as playback.
      window.__weaknet = { firstFrameMs: null, presented: 0, waitingAt: null, rebufferMs: 0, errors: [] };
      window.__weaknetClock = { ticks: 0, lastTick: performance.now(), maxGap: 0 };
      setInterval(() => {
        const clock = window.__weaknetClock, now = performance.now();
        clock.maxGap = Math.max(clock.maxGap, now - clock.lastTick);
        clock.lastTick = now; clock.ticks++;
      }, 1_000);
      const seen = new WeakSet();
      const observe = () => document.querySelectorAll("video").forEach((video) => {
        if (seen.has(video)) return; seen.add(video);
        const state = window.__weaknet;
        const frame = () => { state.firstFrameMs ??= performance.now(); state.presented++; video.requestVideoFrameCallback(frame); };
        if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(frame);
        video.addEventListener("waiting", () => { if (state.firstFrameMs !== null && !video.seeking) state.waitingAt ??= performance.now(); });
        for (const kind of ["playing", "ended", "seeking"]) video.addEventListener(kind, () => {
          if (state.waitingAt !== null) { state.rebufferMs += performance.now() - state.waitingAt; state.waitingAt = null; }
        });
      });
      new MutationObserver(observe).observe(document, { childList: true, subtree: true }); observe();
    }, { userId: user.id, mode });
    page = await context.newPage();
    page.on("close", () => note("page-close"));
    page.on("crash", () => note("page-crash"));
    page.on("pageerror", (error) => errors.push(error.stack || String(error)));
    page.on("requestfailed", (request) => note("request-failed", { path: new URL(request.url()).pathname, method: request.method(), error: request.failure()?.errorText }));
    const mediaRequests = [];
    page.on("response", (response) => { if (/\.(ts|m4s)(\?|$)|\/api\/video\?/.test(response.url()) && response.ok()) mediaRequests.push({ at: Date.now(), url: new URL(response.url()).pathname }); });
    const browserCdp = await browser.newBrowserCDPSession();
    browserCdp.on("Target.targetDestroyed", (event) => note("target-destroyed", event));
    browserCdp.on("Target.targetCrashed", (event) => note("target-crashed", event));
    await browserCdp.send("Target.setDiscoverTargets", { discover: true });
    const cdp = await context.newCDPSession(page);
    cdp.on("Inspector.detached", (event) => note("inspector-detached", event));
    cdp.on("Inspector.targetCrashed", (event) => note("inspector-crashed", event));
    await cdp.send("Inspector.enable");
    for (const kind of ["playerErrorsRaised", "playerEventsAdded", "playerPropertiesChanged"]) {
      cdp.on(`Media.${kind}`, (event) => note(`media-${kind}`, event));
    }
    await cdp.send("Media.enable").catch((error) => note("media-diagnostics-unavailable", String(error)));
    await cdp.send("Network.enable");
    const network = async (p, offline = false) => cdp.send("Network.emulateNetworkConditions", { offline, latency: p.latency, downloadThroughput: offline ? 0 : p.mbps * 1_000_000 / 8, uploadThroughput: offline ? 0 : -1 });
    await network(profile);
    phase = "navigation";
    await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=${episode}&file=0&autoplay=1`, { waitUntil: "domcontentloaded", timeout: 90_000 });
    let sampling = false;
    heartbeat = setInterval(async () => {
      if (sampling || page.isClosed()) return;
      sampling = true;
      try { lastState = await state(page); note("heartbeat", { ...lastState, events: lastState.events.slice(-12) }); console.log(`PROGRESS ${profile.id} t=${lastState.t.toFixed(1)} frames=${lastState.frames} paused=${lastState.paused}`); }
      catch (error) { note("heartbeat-error", String(error)); }
      finally { sampling = false; }
    }, 15_000);
    note("action-start");
    const result = await action({ page, network, mediaRequests, setPhase: (next) => { phase = next; note("phase"); } });
    note("action-finish");
    return { ...result, pageErrors: errors, ok: Boolean(result.ok) && errors.length === 0 };
  } catch (error) {
    note("action-error", error.stack || String(error));
    const wrapped = new Error(String(error), { cause: error });
    wrapped.diagnostics = { phase, pageErrors: errors, lifecycle: [...lifecycleEvents], lastState, connected: browser?.isConnected() ?? false, pageClosed: page?.isClosed() ?? null };
    throw wrapped;
  } finally {
    clearInterval(heartbeat);
    expectedClose = true;
    note("cleanup-start");
    await browser?.close();
    await lifecycleWrites;
  }
}
async function state(page) {
  return page.evaluate(() => {
    const v = document.querySelector("video"), m = window.__aniplayerMetrics, o = window.__weaknet;
    const source = [...(m?.events || [])].reverse().find((e) => e.kind === "source_start")?.value || 0;
    let ahead = 0;
    for (let i = 0; v && i < v.buffered.length; i++) if (v.currentTime >= v.buffered.start(i) - .1 && v.currentTime <= v.buffered.end(i)) ahead = v.buffered.end(i) - v.currentTime;
    return { rendererClock: { ...window.__weaknetClock }, rendererNow: performance.now(), rendererWallTime: Date.now(), visibility: document.visibilityState, playbackRate: v?.playbackRate ?? null, readyState: v?.readyState ?? 0, networkState: v?.networkState ?? 0, t: source + (v?.currentTime || 0), paused: v?.paused ?? true, ended: v?.ended ?? false, seeking: v?.seeking ?? false, ahead, frames: o?.presented || 0, firstFrameMs: o?.firstFrameMs ?? null,
      rebufferMs: (o?.rebufferMs || 0) + (o?.waitingAt === null ? 0 : performance.now() - (o?.waitingAt ?? performance.now())),
      events: (m?.events || []).slice(-500), error: document.querySelector(".player-error")?.textContent || null,
      assets: performance.getEntriesByType("resource").filter((entry) => new URL(entry.name).pathname.startsWith("/assets/")).map((entry) => ({ path: new URL(entry.name).pathname, initiatorType: entry.initiatorType, start: entry.startTime, duration: entry.duration, transferSize: entry.transferSize, encodedBodySize: entry.encodedBodySize })),
      droppedFrames: v?.getVideoPlaybackQuality?.().droppedVideoFrames || 0 };
  });
}
async function until(page, predicate, budget = 90_000) {
  const deadline = Date.now() + budget;
  let value;
  do { value = await state(page); if (predicate(value)) return value; if (value.ended) break; await page.waitForTimeout(250); } while (Date.now() < deadline);
  throw new Error(`timed out: ${JSON.stringify({ ...value, events: value?.events?.slice(-8) })}`);
}
async function playing(page) { return until(page, (s) => !s.paused && s.frames >= 30 && s.t >= 1); }
async function sample(kind, profile, number, action) {
  if (!selectedKinds.includes(kind)) return;
  try { await record({ kind, profile: profile.id, sample: number, ...await withPage(profile, action) }); }
  catch (error) {
    await record({ kind, profile: profile.id, sample: number, ok: false, outcome: error.diagnostics?.phase === "startup" ? "never-started" : error.diagnostics?.phase === "recovery" ? "recovery-failed" : "sample-failed", error: String(error), diagnostics: error.diagnostics ?? null });
    if (error.diagnostics?.phase === "startup") {
      throw new Error("startup precondition failed; remaining planned samples not attempted", { cause: error });
    }
    if (error.diagnostics?.lifecycle.some((e) => !e.expectedClose && ["page-close", "page-crash", "browser-disconnected"].includes(e.kind))) {
      throw new Error("unexpected browser target loss; remaining samples stopped", { cause: error });
    }
  }
}
function fragHeights(s) { return s.events.filter((e) => e.kind === "abr_probe").map((e) => Number(/frag=(\d+)p/.exec(e.detail || "")?.[1])).filter(Boolean); }
try {
  await checkpoint();
  for (const profile of profiles) {
    for (let number = 1; number <= N; number++) {
      await sample("start", profile, number, async ({ page }) => {
        const s = await playing(page);
        return { ok: s.firstFrameMs !== null && s.firstFrameMs <= 5_000, functional: true, firstFrameMs: s.firstFrameMs, targetMs: 5_000, origin: "navigation-to-presented-frame", cacheClass: number === 1 ? "first-use-in-runtime-check-start-response" : "reused-runtime", assets: s.assets, events: s.events };
      });
    }
    for (let number = 1; number <= N; number++) {
      await sample("recovery", profile, number, async ({ page, network, mediaRequests, setPhase }) => {
        setPhase("startup");
        const started = await playing(page);
        setPhase("depletion");
        await network(profile, true);
        const offlineAt = Date.now();
        let stationaryAt = 0, previous = await state(page), stalled;
        // Prove depletion. Offline playback from cache is a separate outcome.
        while (Date.now() - offlineAt < 65_000) {
          await page.waitForTimeout(500); const s = await state(page);
          if (s.ahead < .5 && Math.abs(s.t - previous.t) < .1 && s.frames === previous.frames && !s.ended) stationaryAt ||= Date.now();
          else stationaryAt = 0;
          if (stationaryAt && Date.now() - stationaryAt >= 3_000) { stalled = s; break; }
          previous = s;
        }
        if (!stalled) {
          const last = await state(page);
          const outcome = last.paused && last.ahead >= .5 ? "gate-held-buffer" : "buffer-never-depleted";
          await network(profile);
          return { ok: false, outcome, recoveryMs: null, offlineMs: Date.now() - offlineAt, started, last };
        }
        setPhase("recovery");
        const onlineAt = Date.now(); await network(profile);
        const resumed = await until(page, (s) => !s.paused && s.frames >= stalled.frames + 30 && s.t >= stalled.t + 2 && mediaRequests.some((r) => r.at >= onlineAt), 90_000);
        return { ok: true, recoveryMs: Date.now() - onlineAt, offlineMs: onlineAt - offlineAt, stalledAt: stalled.t, newFrames: resumed.frames - stalled.frames, advance: resumed.t - stalled.t, newMediaResponses: mediaRequests.filter((r) => r.at >= onlineAt).length };
      });
    }
  }
  await sample("continuous-10min", availableProfiles[1], 1, async ({ page }) => {
    const start = await playing(page), startedAt = Date.now(); let last = start, advance = 0;
    while (Date.now() - startedAt < 600_000) {
      await page.waitForTimeout(500); const s = await state(page);
      if (s.ended || s.error) throw new Error("ended or error during continuous window");
      const delta = s.t - last.t;
      if (!s.seeking && delta > 0 && delta < 2) advance += delta;
      last = s;
    }
    return { ok: advance >= 570 && last.rebufferMs - start.rebufferMs <= 6_000, windowMs: Date.now() - startedAt, playedSeconds: advance, rebufferMs: last.rebufferMs - start.rebufferMs, droppedFrames: last.droppedFrames - start.droppedFrames };
  });
  await sample("auto-bandwidth-step", { id: "5-0.8-5M", mbps: 5, latency: 60 }, 1, async ({ page, network }) => {
    await playing(page); await page.waitForTimeout(45_000); const high = await state(page);
    await network({ mbps: .8, latency: 120 }); await page.waitForTimeout(60_000); const low = await state(page);
    await network({ mbps: 5, latency: 60 }); await page.waitForTimeout(60_000); const final = await state(page);
    const seq = fragHeights(final), highIndex = seq.findIndex((h) => h >= 720), lowIndex = seq.findIndex((h, i) => i > highIndex && h <= 360);
    const down = highIndex >= 0 && lowIndex > highIndex;
    const up = down && seq.slice(lowIndex + 1).some((h) => h >= 720);
    return { ok: down && up && low.t > high.t + 30 && final.t > low.t + 40 && !final.paused, highToLow: down, lowToHigh: up, positions: [high.t, low.t, final.t], fragHeights: seq };
  });
} catch (error) {
  runFailure = error.stack || String(error);
  console.error(runFailure);
  process.exitCode = 1;
} finally {
  const report = await checkpoint(true);
  process.exitCode = runFailure || report.failedCount || !report.completedPlan || N < 20 ? 1 : 0;
  await lifecycleWrites;
  await run.finish();
}
