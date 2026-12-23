// Fixed EP3 210s seek: preserve the ordinary matrix and independently exercise
// the late-source buffering/heartbeat interaction. Never edit video.currentTime.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { resetProgress } from "./resetProgress.mjs";
import { pollPage } from "./pollPage.mjs";
import { advancingPair, seekFromControls } from "./uiActions.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("watchroom-tail");
let browser, releaseMetadata;
const responseReads = [];
const result = { passed: false, target: 210, pairs: [], requests: [], responses: [], errors: [] };
const read = (page) => page.evaluate(() => {
  const v = document.querySelector("video"), events = window.__aniplayerMetrics?.events || [];
  const start = [...events].reverse().find((e) => e.kind === "source_start")?.value ?? 0;
  let ahead = 0;
  for (let i = 0; v && i < v.buffered.length; i++) if (v.currentTime >= v.buffered.start(i) - .1 && v.currentTime <= v.buffered.end(i)) ahead = v.buffered.end(i) - v.currentTime;
  return { absoluteTime: start + (v?.currentTime || 0), decodedFrames: v?.getVideoPlaybackQuality().totalVideoFrames || 0,
    paused: v?.paused ?? true, seeking: v?.seeking ?? false, ahead, sourceStart: start,
    episode: Number(new URL(location.href).searchParams.get("episode")), ended: v?.ended ?? false, mediaDuration: v?.duration ?? null,
    sourceAttachments: events.filter((e) => e.kind === "source_start"),
    events: events.filter((e) => /room_|buffer_gate|source_start|lease_stop/.test(e.kind)).slice(-120) };
});
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  const pages = [];
  const ids = [];
  for (const [role, cookie] of [["host", run.session.cookie], ["guest", run.session.guestCookie]]) {
    const session = { ...run.session, cookie };
    await resetProgress(session, 3);
    const auth = await (await fetch(session.base + "/api/v1/auth/state", { headers: { Cookie: `ab_monitor_session=${cookie}` } })).json();
    ids.push(auth.user.id);
    const context = await browser.newContext();
    await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: session.base }]);
    await context.addInitScript((id) => localStorage.setItem(`ab-player-mode:${id}`, "data-saver"), auth.user.id);
    const page = await context.newPage();
    if (role === "guest") {
      const metadataReady = new Promise((resolve) => { releaseMetadata = resolve; });
      await page.route("**/api/video/meta?*", async (route) => {
        await metadataReady;
        await route.continue();
      });
    }
    page.on("pageerror", (e) => result.errors.push({ role, error: String(e) }));
    page.on("request", (r) => {
      if (["/api/transcode/start", "/api/transcode/stop"].includes(new URL(r.url()).pathname)) {
        result.requests.push({ role, at: Date.now(), path: new URL(r.url()).pathname, body: r.postDataJSON() });
      }
    });
    page.on("response", (response) => {
      if (new URL(response.url()).pathname !== "/api/transcode/start") return;
      const at = Date.now();
      responseReads.push(response.json().then((body) => {
        result.responses.push({ role, at, httpStatus: response.status(), key: body.key,
          status: body.status, ready: body.ready, activeCount: body.active_count,
          maxActive: body.max_active, startTime: body.source?.start_time, sourceDuration: body.source?.duration ?? body.duration,
          clientCount: body.client_count, replacedKeys: body.replaced_keys });
      }).catch((error) => result.responses.push({ role, at, error: String(error) })));
    });
    const cdp = await context.newCDPSession(page);
    await cdp.send("Network.enable");
    await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: role === "host" ? 40 : 250, downloadThroughput: (role === "host" ? 10 : 1.5) * 1_000_000 / 8, uploadThroughput: -1 });
    pages.push(page);
  }
  if (ids[0] === ids[1]) throw new Error("distinct accounts required");
  const [host, guest] = pages;
  const playing = (page) => pollPage(page, () => {
    const v = document.querySelector("video");
    return v && !v.paused && !v.seeking && v.currentTime > 1 && v.getVideoPlaybackQuality().totalVideoFrames >= 30;
  }, null, { timeout: 45_000 });
  await host.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=3&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await playing(host);
  await host.locator(".watch-room-button").click();
  await host.locator('input[maxlength="40"]').fill("尾段同步测试");
  await host.locator("button", { hasText: "创建房间" }).click();
  await pollPage(host, () => new URL(location.href).searchParams.has("room"), null);
  await guest.goto(host.url(), { waitUntil: "domcontentloaded" });
  await pollPage(guest, () => window.__aniplayerRoomRole === "guest", null);
  result.metadataReleasedAt = Date.now();
  result.noPrematureGuestStart = !result.requests.some((r) => r.role === "guest" && r.path.endsWith("/start"));
  releaseMetadata();
  await playing(guest);
  result.before = { host: await read(host), guest: await read(guest) };
  result.seekAt = Date.now();
  await seekFromControls(host, 210);
  let previous = null, held = 0;
  const deadline = Date.now() + 45_000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 1_000));
    const [h, g] = await Promise.all([read(host), read(guest)]);
    const pair = { host: h, guest: g };
    const gap = Math.abs(h.absoluteTime - g.absoluteTime);
    const valid = h.episode === 3 && g.episode === 3 && h.absoluteTime >= 209 && g.absoluteTime >= 209 && gap <= 5 && advancingPair(previous, pair);
    held = valid ? held + 1 : 0;
    result.pairs.push({ at: Date.now(), gap, ...pair });
    previous = pair;
    if (held >= 3) { result.converged = true; break; }
  }
  const starts = result.requests.filter((r) => r.role === "guest" && r.path.endsWith("/start") && r.at >= result.seekAt);
  // Library polling can repeat start for one key. Count actual source attachments.
  const rebuilds = previous?.guest.sourceAttachments.filter((e) => e.at >= result.seekAt) || [];
  result.guestStartRequests = starts;
  result.guestSourceAttachments = rebuilds;
  // A guest may follow through its existing encoded window. Forcing it to
  // transcode contradicts the product's reuse path; the host must exercise tail startup.
  const hostAttachments = previous?.host.sourceAttachments.filter((e) => e.at >= result.seekAt) || [];
  result.guestPath = rebuilds.length ? "new-source" : "existing-source";
  result.hostTailAttached = hostAttachments.some((e) => e.value >= 209);
  result.hostSourceAttachments = hostAttachments;
  result.tailTranscodeStarted = result.requests.some((r) => r.role === "host" && r.at >= result.seekAt
    && r.path.endsWith("/start") && Number(r.body?.start_time) >= 209);
  result.passed = Boolean(result.noPrematureGuestStart && result.tailTranscodeStarted && result.hostTailAttached
    && result.converged && rebuilds.length <= 1 && hostAttachments.length === 1 && result.errors.length === 0);
  await host.screenshot({ path: path.join(run.outDir, "host.png") });
  await guest.screenshot({ path: path.join(run.outDir, "guest.png") });
} catch (error) { result.error = error.stack || String(error); }
finally {
  releaseMetadata?.();
  await Promise.allSettled(responseReads);
  await browser?.close();
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify(result, null, 2));
  process.exitCode = result.passed ? 0 : 1;
  console.log(`${result.passed ? "PASS" : "FAIL"} fixed 210s room seek`, run.outDir);
  await run.finish();
}
