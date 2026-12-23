// Same-quality end-to-end startup benchmark. Uses only the owned synthetic runtime.
// A presented paused frame is not playback: require >1s / >=24 decoded frames
// of continuous movement, then retain eight seconds of post-start evidence.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun(`startup-${process.env.STARTUP_LABEL || "baseline"}`);
const { base, cookie, items } = run.session;
const bangumiId = items[0].id;
const call = async (url, body) => {
  const r = await fetch(base + url, { method: body ? "PUT" : "GET", headers: { Cookie: `ab_monitor_session=${cookie}`, "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
};
const cases = [
  { name: "lan-direct", episode: 1, measuredKbps: 50000 },
  { name: "lan-compatibility", episode: 2, measuredKbps: 50000 },
  { name: "lan-resume", episode: 1, measuredKbps: 50000, position: 30 },
  { name: "lan-compatibility-resume", episode: 2, measuredKbps: 50000, position: 30 },
  { name: "weak-measured", episode: 2, measuredKbps: 800, networkMbps: 0.8, expectedHeight: 360 },
  { name: "lan-browser-hint", episode: 1, browserKbps: 1500 },
  { name: "lan-subtitles-slow", episode: 1, measuredKbps: 50000, subtitlesDelay: 2200 },
];
const chosen = process.env.STARTUP_CASES?.split(",");
const selected = cases.filter(c => !chosen || chosen.includes(c.name));
const sampleCount = Number(process.env.STARTUP_SAMPLES || 3);
const samples = [];
let browser;
try {
  if (!selected.length || chosen?.some(name => !cases.some(c => c.name === name))) throw new Error("unknown or empty startup scenario selection");
  if (!Number.isInteger(sampleCount) || sampleCount < 1) throw new Error("STARTUP_SAMPLES must be a positive integer");
  const { user } = await call("/api/v1/auth/state");
  browser = await chromium.launch({ headless: process.env.STARTUP_HEADED !== "1", executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  for (const scenario of selected) {
    for (let n = 0; n < sampleCount; n++) {
      await call("/api/v1/watch-progress", { bangumi_id: bangumiId, episode: scenario.episode, file: 0, position: scenario.position || 0, duration: 90, revision: Date.now() });
      const context = await browser.newContext();
      await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
      await context.addInitScript(({ userId, scenario }) => {
        localStorage.setItem(`ab-player-mode:${userId}`, "auto");
        localStorage.setItem(`ab-player-audio:${userId}`, JSON.stringify({ volume: 1, muted: true }));
        Object.defineProperty(navigator, "connection", { configurable: true, value: Object.assign(new EventTarget(), { type: "ethernet", effectiveType: "4g", downlink: (scenario.browserKbps || 50000) / 1000, saveData: false }) });
        if (scenario.measuredKbps) localStorage.setItem("ab-player-throughput-v1", JSON.stringify({ kbps: scenario.measuredKbps, at: Date.now(), network: `ethernet:4g:${navigator.connection.downlink}:false` }));
        window.__startupTrace = [];
        const observe = () => {
          const v = document.querySelector("video");
          if (!v || v.dataset.startupObserved) return;
          v.dataset.startupObserved = "1";
          for (const event of ["loadstart", "loadedmetadata", "loadeddata", "canplay", "playing", "waiting", "pause", "seeking", "seeked", "error"]) v.addEventListener(event, () => window.__startupTrace.push({ event, at: Date.now(), t: v.currentTime, width: v.videoWidth, height: v.videoHeight, frames: v.getVideoPlaybackQuality().totalVideoFrames }));
        };
        new MutationObserver(observe).observe(document, { childList: true, subtree: true });
      }, { userId: user.id, scenario });
      if (scenario.subtitlesDelay) await context.route("**/api/subtitles?**", async route => { const response = await route.fetch(); await new Promise(r => setTimeout(r, scenario.subtitlesDelay)); await route.fulfill({ response }); });
      const page = await context.newPage();
      if (scenario.networkMbps) {
        const cdp = await context.newCDPSession(page);
        await cdp.send("Network.enable");
        await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 40, downloadThroughput: scenario.networkMbps * 1000000 / 8, uploadThroughput: 1000000 });
      }
      const errors = [], requests = [];
      const started = Date.now();
      // Durations must use a monotonic clock: wall-clock corrections must not
      // shorten the continuity observation or inflate navigation latency.
      const startedMonotonic = performance.now();
      page.on("pageerror", e => errors.push(String(e)));
      page.on("response", async r => {
        if (!/\/api\/(video\/meta|transcode\/(start|status)|subtitles\?|v1\/watch-progress\/item)/.test(r.url())) return;
        const row = { url: r.url().replace(base, ""), at: performance.now() - startedMonotonic, status: r.status(), body: r.request().postData() };
        requests.push(row);
        if (r.url().includes("/transcode/start")) try { const s = await r.json(); row.result = { key: s.key, ready: s.ready, status: s.status, source: s.source, quality: s.quality }; } catch {}
      });
      await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=${scenario.episode}&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
      let anchor = null, stableAt = null, last = null;
      for (let i = 0; i < 180; i++) {
        last = await page.evaluate(() => { const v = document.querySelector("video"); return v && { at: performance.now(), t: v.currentTime, frames: v.getVideoPlaybackQuality().totalVideoFrames, paused: v.paused, ready: v.readyState, width: v.videoWidth, height: v.videoHeight }; });
        if (last && !last.paused && last.ready >= 3) {
          anchor ??= { ...last };
          if (last.t - anchor.t >= 1 && last.frames - anchor.frames >= 24) { stableAt = anchor.at; break; }
        } else anchor = null;
        await page.waitForTimeout(250);
      }
      const continuity = [];
      if (stableAt !== null) {
        // Use the page clock for both playback and observation. A browser/host
        // clock mismatch must not label 6s of real observation as an 8s stall.
        // Host monotonic time is only a safety ceiling, never the pass predicate.
        const hostDeadline = performance.now() + 30000;
        while (performance.now() < hostDeadline) {
          const point = await page.evaluate(() => {
            const v = document.querySelector("video");
            return { at: Date.now(), monotonic: performance.now(), t: v.currentTime, frames: v.getVideoPlaybackQuality().totalVideoFrames,
              ready: v.readyState, paused: v.paused, seeking: v.seeking, rate: v.playbackRate,
              visibility: document.visibilityState,
              ahead: v.buffered.length ? v.buffered.end(v.buffered.length - 1) - v.currentTime : 0 };
          });
          continuity.push(point);
          if (point.monotonic - last.at >= 8000) break;
          await page.waitForTimeout(250);
        }
      }
      const evidence = await page.evaluate(() => { const v = document.querySelector("video"); return { trace: window.__startupTrace, metrics: window.__aniplayerMetrics?.events, resources: performance.getEntriesByType("resource").map(r => ({ name: new URL(r.name).pathname, start: r.startTime, duration: r.duration, bytes: r.transferSize })), final: v && { t: v.currentTime, frames: v.getVideoPlaybackQuality().totalVideoFrames, paused: v.paused, height: v.videoHeight, muted: v.muted, rate: v.playbackRate, error: v.error?.message } }; });
      const observationMs = continuity.length ? continuity.at(-1).monotonic - last.at : 0;
      const passed = stableAt !== null && observationMs >= 8000 && !errors.length && !evidence.final?.paused && !evidence.final?.error
        && evidence.final.height === (scenario.expectedHeight || 1080) && evidence.final.t - last.t >= 7
        && requests.filter(r => r.url === "/api/transcode/start").length <= 1;
      const sample = { scenario, n, started, stableAt, observationMs, passed, errors, requests, continuity, headed: process.env.STARTUP_HEADED === "1", ...evidence };
      samples.push(sample);
      await fs.appendFile(path.join(run.outDir, "samples.jsonl"), JSON.stringify(sample) + "\n");
      console.log(JSON.stringify({ scenario: scenario.name, n, stableAt, passed, height: evidence.final?.height, starts: requests.filter(r => r.url === "/api/transcode/start").length, errors }));
      await context.close();
      await new Promise(r => setTimeout(r, 500));
    }
  }
  await fs.writeFile(path.join(run.outDir, "report.json"), JSON.stringify({ samples, buildInfo: run.buildInfo }, null, 2));
  await run.finish();
  if (samples.some(s => !s.passed)) process.exitCode = 1;
} finally { await browser?.close(); await run.release(); }
