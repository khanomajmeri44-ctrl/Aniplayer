// Frozen browser regression: the first paused frame must not turn the startup
// gate into a rebuffer gate or count as congestion before playback ever began.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { resetProgress } from "./resetProgress.mjs";
import { pollPage } from "./pollPage.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("startup-delivery");
const evidence = { passed: false, errors: [], starts: [], secondFragmentHeld: false };
let browser, releaseFragment;
try {
  await resetProgress(run.session, 2);
  const auth = await fetch(run.session.base + "/api/v1/auth/state", { headers: { Cookie: `ab_monitor_session=${run.session.cookie}` } });
  const { user } = await auth.json();
  browser = await chromium.launch({ headless: true, executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  const context = await browser.newContext();
  await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: run.session.base }]);
  await context.addInitScript(userId => {
    localStorage.setItem(`ab-player-audio:${userId}`, JSON.stringify({ muted: true, volume: 1 }));
    localStorage.setItem(`ab-player-mode:${userId}`, "auto");
    const c = navigator.connection || {};
    localStorage.setItem("ab-player-throughput-v1", JSON.stringify({ kbps: 50000, at: Date.now(), network: `${c.type || ""}:${c.effectiveType || ""}:${c.downlink || ""}:${Boolean(c.saveData)}` }));
  }, user.id);
  const hold = new Promise(resolve => { releaseFragment = resolve; });
  await context.route("**/seg_00001.ts*", async route => {
    evidence.secondFragmentHeld = true;
    await hold;
    await route.continue().catch(() => undefined);
  });
  const page = await context.newPage();
  page.on("pageerror", e => evidence.errors.push(String(e)));
  page.on("request", r => { if (new URL(r.url()).pathname === "/api/transcode/start") evidence.starts.push(r.postDataJSON()); });
  await page.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=2&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await pollPage(page, () => { const v = document.querySelector("video"); return v?.paused && v.currentTime < .1 && v.getVideoPlaybackQuality().totalVideoFrames >= 1; }, null, { timeout: 30_000 });
  await page.waitForTimeout(1500);
  evidence.beforeRelease = await page.evaluate(() => ({ metrics: window.__aniplayerMetrics.events, time: document.querySelector("video").currentTime, paused: document.querySelector("video").paused, frames: document.querySelector("video").getVideoPlaybackQuality().totalVideoFrames }));
  releaseFragment();
  await pollPage(page, () => { const v = document.querySelector("video"); return v && !v.paused && v.currentTime > 3 && v.getVideoPlaybackQuality().totalVideoFrames >= 50; }, null, { timeout: 30_000 });
  evidence.afterRelease = await page.evaluate(() => ({ metrics: window.__aniplayerMetrics.events, time: document.querySelector("video").currentTime, paused: document.querySelector("video").paused, height: document.querySelector("video").videoHeight }));
  const before = evidence.beforeRelease.metrics;
  evidence.passed = evidence.secondFragmentHeld && evidence.beforeRelease.paused && evidence.beforeRelease.time < .1
    && before.some(e => e.kind === "first_frame")
    && before.some(e => e.kind === "buffer_gate_wait" && e.value === 3)
    && !before.some(e => e.kind === "stall" || e.kind === "profile_switch" || e.kind === "continuous_playback" || (e.kind.startsWith("buffer_gate_") && e.value === 8))
    && evidence.afterRelease.height === 1080 && evidence.starts.length === 1 && !evidence.errors.length;
} catch (error) { evidence.failure = String(error); }
finally {
  releaseFragment?.();
  await browser?.close();
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({ passed: evidence.passed, failure: evidence.failure, starts: evidence.starts.length, errors: evidence.errors }));
  await run.finish();
  process.exitCode = evidence.passed ? 0 : 1;
}
