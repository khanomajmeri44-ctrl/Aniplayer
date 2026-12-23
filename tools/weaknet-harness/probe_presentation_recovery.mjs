// Controlled browser fault: hold the real media playbackRate at zero while its
// play intent remains active. No fake time/frame getters or direct helper calls.
// This tests bounded recovery wiring, not the origin of R6's decoder freeze.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { resetProgress } from "./resetProgress.mjs";
import { pollPage } from "./pollPage.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("presentation-recovery");
let browser, page;
const evidence = { passed: false, errors: [], starts: [], injection: "native defaultPlaybackRate=0 plus persistent playbackRate=0" };
try {
  await resetProgress(run.session, 4);
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  const context = await browser.newContext();
  await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: run.session.base }]);
  page = await context.newPage();
  page.on("pageerror", (e) => evidence.errors.push(String(e)));
  page.on("request", (r) => { if (new URL(r.url()).pathname === "/api/transcode/start") evidence.starts.push({ at: Date.now(), body: r.postDataJSON() }); });
  await page.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=4&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await pollPage(page, () => {
    const v = document.querySelector("video");
    return v && !v.paused && !v.seeking && v.currentTime > 2 && v.getVideoPlaybackQuality().totalVideoFrames >= 30
      && [...Array(v.buffered.length).keys()].some((i) => v.buffered.start(i) <= v.currentTime && v.buffered.end(i) - v.currentTime >= 10);
  }, null, { timeout: 60_000 });
  evidence.initialStarts = evidence.starts.length;
  evidence.injectedAt = Date.now();
  evidence.premise = await page.evaluate(() => {
    const v = document.querySelector("video");
    const fault = { enabled: true, originalDefault: v.defaultPlaybackRate, samples: [], timer: null };
    window.__presentationFault = fault;
    const hold = () => {
      if (!fault.enabled) return;
      const media = document.querySelector("video");
      if (!media) return;
      // load/reattach can restore the default rate without our original
      // ratechange handler winning that race. Freeze the native default too.
      if (media.defaultPlaybackRate !== 0) media.defaultPlaybackRate = 0;
      if (media.playbackRate !== 0) media.playbackRate = 0;
    };
    for (const event of ["ratechange", "loadedmetadata", "emptied"]) document.addEventListener(event, hold, true);
    hold();
    fault.timer = setInterval(() => {
      const media = document.querySelector("video");
      fault.samples.push({ at: Date.now(), rate: media?.playbackRate, defaultRate: media?.defaultPlaybackRate,
        paused: media?.paused, seeking: media?.seeking, readyState: media?.readyState,
        time: media?.currentTime, frames: media?.getVideoPlaybackQuality().totalVideoFrames,
        actions: (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "presentation_recovery").map((e) => e.detail) });
      hold();
    }, 100);
    return { paused: v.paused, rate: v.playbackRate, time: v.currentTime, frames: v.getVideoPlaybackQuality().totalVideoFrames };
  });
  if (evidence.premise.paused || evidence.premise.rate !== 0) throw new Error("clock-freeze injection premise failed");
  await pollPage(page, () => (window.__aniplayerMetrics?.events || []).some((e) => e.kind === "presentation_recovery" && e.detail === "give-up"), null, { timeout: 60_000 });
  evidence.actions = await page.evaluate(() => (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "presentation_recovery"));
  evidence.terminal = await page.evaluate(() => ({ paused: document.querySelector("video").paused, error: document.querySelector(".player-error")?.textContent }));
  evidence.startsAtTerminal = evidence.starts.length;
  await page.evaluate(() => {
    for (let i = 0; i < 15; i++) {
      window.dispatchEvent(new Event("online"));
      document.dispatchEvent(new Event("visibilitychange"));
    }
  });
  await new Promise((resolve) => setTimeout(resolve, 3_000));
  evidence.afterEvents = await page.evaluate(() => ({ paused: document.querySelector("video").paused,
    actions: (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "presentation_recovery"),
    internalSeeks: (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "internal_seek_wait") }));
  evidence.startsAfterEvents = evidence.starts.length;
  // Remove only the injected fault, then require the actual user retry button.
  evidence.faultSamples = await page.evaluate(() => window.__presentationFault.samples);
  evidence.persistentAfterReattach = evidence.faultSamples.filter((s) => s.actions.includes("reattach")
    && !s.actions.includes("give-up") && s.rate === 0 && s.defaultRate === 0
    && !s.paused && !s.seeking && s.readyState >= 3).length >= 20;
  await page.evaluate(() => {
    const fault = window.__presentationFault;
    fault.enabled = false;
    clearInterval(fault.timer);
    const video = document.querySelector("video");
    video.defaultPlaybackRate = fault.originalDefault;
    video.playbackRate = 1;
  });
  await page.getByRole("button", { name: "重试兼容播放" }).click();
  await pollPage(page, () => {
    const v = document.querySelector("video");
    return !v.paused && !v.seeking && v.currentTime > 1 && v.getVideoPlaybackQuality().totalVideoFrames >= 30;
  }, null, { timeout: 45_000 });
  const first = await page.evaluate(() => ({ t: document.querySelector("video").currentTime, f: document.querySelector("video").getVideoPlaybackQuality().totalVideoFrames }));
  await pollPage(page, (first) => {
    const v = document.querySelector("video");
    return !v.paused && !v.seeking && v.currentTime >= first.t + 1 && v.getVideoPlaybackQuality().totalVideoFrames >= first.f + 20;
  }, first, { timeout: 5_000 });
  evidence.passed = evidence.persistentAfterReattach && evidence.actions.map((e) => e.detail).join(",") === "nudge,reattach,give-up"
    && evidence.terminal.paused && evidence.terminal.error?.includes("画面停止推进")
    && evidence.startsAtTerminal === evidence.initialStarts && evidence.startsAfterEvents === evidence.startsAtTerminal
    && evidence.afterEvents.paused && evidence.afterEvents.actions.length === 3
    && evidence.starts.length > evidence.startsAtTerminal && evidence.errors.length === 0;
} catch (error) { evidence.error = error.stack || String(error); }
finally {
  // Keep actions and injection validity even when the expected terminal action
  // never arrives. A timeout must not erase the evidence needed to explain it.
  if (page && !page.isClosed()) {
    evidence.finalSnapshot = await page.evaluate(() => ({
      faultSamples: window.__presentationFault?.samples,
      events: window.__aniplayerMetrics?.events,
      rate: document.querySelector("video")?.playbackRate,
      paused: document.querySelector("video")?.paused,
      error: document.querySelector(".player-error")?.textContent,
    })).catch((error) => ({ captureError: String(error) }));
  }
  await browser?.close();
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify(evidence, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
  console.log(`${evidence.passed ? "PASS" : "FAIL"} controlled presentation recovery`, run.outDir);
  await run.finish();
}
