import { resetProgress } from "./resetProgress.mjs";
import { isSubtitleCatalog } from "./requestMatchers.mjs";
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";
import { pollPage } from "./pollPage.mjs";
import { seekFromControls } from "./uiActions.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("subtitle-lifecycle");
const results = [];
let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  // Both early and late catalogs must survive HLS initialization, for EP1 and EP3.
  for (const episode of [1, 3]) for (const delay of [0, 2_000]) {
    const context = await browser.newContext();
    await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: run.session.base }]);
    const page = await context.newPage();
    const row = { episode, delay, pageErrors: [], vttResponses: [], passed: false };
    page.on("pageerror", (error) => row.pageErrors.push(error.stack || String(error)));
    const responses = [];
    page.on("response", (response) => {
      if (new URL(response.url()).pathname === "/api/subtitles/vtt") responses.push(response.text().then((body) => row.vttResponses.push({ status: response.status(), hasFirst: body.includes("第一条"), hasSecond: body.includes("第二条") })).catch(() => undefined));
    });
    try {
      row.progressReset = await resetProgress(run.session, episode);
      if (delay) await page.route(isSubtitleCatalog, async (route) => {
        await new Promise((resolve) => setTimeout(resolve, delay));
        await route.continue().catch(() => undefined);
      });
      await page.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=${episode}&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
      await pollPage(page, () => [...(document.querySelector("video")?.textTracks || [])].some((t) => t.mode === "showing" && t.cues?.length >= 2), null, { timeout: 45_000 });
      await pollPage(page, () => {
        const source = [...(window.__aniplayerMetrics?.events || [])].reverse().find((e) => e.kind === "source_start");
        const video = document.querySelector("video");
        return source?.value === 0 && video?.readyState >= 2 && video.duration > 6;
      }, null, { timeout: 30_000 });
      row.initialSourceStart = await page.evaluate(() => [...(window.__aniplayerMetrics?.events || [])].reverse().find((e) => e.kind === "source_start")?.value ?? null);
      if (row.initialSourceStart !== 0) throw new Error("subtitle fixture resumed at a nonzero source start");
      row.cues = [];
      for (const [position, text] of [[1, "第一条"], [6, "第二条"]]) {
        await seekFromControls(page, position);
        await pollPage(page, ({ position, text }) => {
          const v = document.querySelector("video");
          return v && Math.abs(v.currentTime - position) < 1.5 && [...v.textTracks].some((track) => track.mode === "showing" && [...(track.activeCues || [])].some((cue) => cue.text.includes(text)));
        }, { position, text }, { timeout: 20_000 });
        row.cues.push(text);
      }
      await Promise.all(responses);
      row.passed = row.pageErrors.length === 0 && row.vttResponses.some((r) => r.status === 200 && r.hasFirst && r.hasSecond);
    } catch (error) { row.error = String(error); }
    finally {
      row.trackState = await page.evaluate(() => [...(document.querySelector("video")?.textTracks || [])].map((t) => ({ mode: t.mode, cues: t.cues?.length ?? null }))).catch(() => null);
      await context.close();
      await Promise.all(responses);
      results.push(row);
      console.log(`${row.passed ? "PASS" : "FAIL"} EP${episode} delay=${delay}`);
      await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify({ results }, null, 2));
    }
  }
} finally {
  await browser?.close();
  process.exitCode = results.length === 4 && results.every((r) => r.passed) ? 0 : 1;
  await run.finish();
}
