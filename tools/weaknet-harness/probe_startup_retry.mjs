import { resetProgress } from "./resetProgress.mjs";
import { isVideoMetadata } from "./requestMatchers.mjs";
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { pollPage } from "./pollPage.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("startup-retry");
const results = [];
let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  for (const persistent of [false, true]) {
    const context = await browser.newContext();
    const row = { persistent, metadataRequests: 0, injectedFailures: 0, pageErrors: [], passed: false };
    await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: run.session.base }]);
    const page = await context.newPage();
    page.on("pageerror", (error) => row.pageErrors.push(String(error)));
    try {
      row.progressReset = await resetProgress(run.session, 4);
      await page.route(isVideoMetadata, async (route) => {
        row.metadataRequests++;
        if (persistent || row.metadataRequests === 1) { row.injectedFailures++; await route.abort("failed"); }
        else await route.continue();
      });
      await page.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=4&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
      if (persistent) {
        await pollPage(page, () => Boolean(document.querySelector(".player-error")?.textContent), null, { timeout: 20_000 });
        await new Promise((resolve) => setTimeout(resolve, 2_000));
        row.passed = row.metadataRequests === 3 && row.injectedFailures === 3;
      } else {
        await pollPage(page, () => {
          const v = document.querySelector("video");
          return v && !v.paused && v.currentTime >= 1 && v.getVideoPlaybackQuality().totalVideoFrames >= 30;
        }, null, { timeout: 45_000 });
        row.metadataRecovered = row.metadataRequests === 2 && row.injectedFailures === 1;
        // Reproduce a late queued waiting event after data is already playable.
        row.before = await page.evaluate(() => {
          const v = document.querySelector("video");
          const ahead = [...Array(v.buffered.length).keys()].map((i) => v.currentTime >= v.buffered.start(i) && v.currentTime <= v.buffered.end(i) ? v.buffered.end(i) - v.currentTime : 0);
          return { frames: v.getVideoPlaybackQuality().totalVideoFrames, readyState: v.readyState, ahead: Math.max(0, ...ahead), paused: v.paused };
        });
        if (row.before.readyState < 3 || row.before.ahead < 1 || row.before.paused) throw new Error("late waiting premise not met");
        await page.evaluate(() => document.querySelector("video").dispatchEvent(new Event("waiting")));
        row.immediatePaused = await page.evaluate(() => document.querySelector("video").paused);
        await pollPage(page, (previousFrames) => {
          const v = document.querySelector("video");
          return !v.paused && v.getVideoPlaybackQuality().totalVideoFrames > previousFrames + 10;
        }, row.before.frames, { timeout: 5_000 });
        row.passed = row.metadataRecovered && !row.immediatePaused;
      }
      row.metrics = await page.evaluate(() => (window.__aniplayerMetrics?.events || []).filter((e) => ["metadata_retry", "waiting_state"].includes(e.kind)));
      row.passed &&= row.pageErrors.length === 0;
    } catch (error) { row.error = String(error); row.passed = false; }
    finally {
      await context.close();
      results.push(row);
      await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify({ results }, null, 2));
    }
  }
} finally {
  await browser?.close();
  process.exitCode = results.length === 2 && results.every((r) => r.passed) ? 0 : 1;
  await run.finish();
}
