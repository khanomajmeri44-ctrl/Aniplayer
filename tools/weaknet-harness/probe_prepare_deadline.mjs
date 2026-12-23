import { resetProgress } from "./resetProgress.mjs";
// Hold the first real EP4 start request, before navigation. No native seek fallback.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";

const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("prepare-deadline");
let browser;
const evidence = { startedAt: null, failedRequests: [], errors: [], starts: 0, clocks: [], deadlineEvents: [], passed: false };
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });
  const context = await browser.newContext();
  await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: run.session.base }]);
  const page = await context.newPage();
  page.on("pageerror", (error) => evidence.errors.push(error.stack || String(error)));
  page.on("requestfailed", (request) => {
    if (new URL(request.url()).pathname === "/api/transcode/start") evidence.failedRequests.push({ at: Date.now(), error: request.failure()?.errorText });
  });
  evidence.progressReset = await resetProgress(run.session, 4);
  await page.addInitScript(() => {
    window.__deadlineClock = { ticks: 0, lastTick: performance.now(), maxGap: 0 };
    setInterval(() => {
      const clock = window.__deadlineClock, now = performance.now();
      clock.maxGap = Math.max(clock.maxGap, now - clock.lastTick);
      clock.lastTick = now; clock.ticks++;
    }, 1_000);
  });
  await page.route("**/api/transcode/start", () => { evidence.startedAt ??= Date.now(); evidence.starts++; });
  await page.goto(`${run.session.base}/watch?bangumi_id=${run.session.items[0].id}&episode=4&file=0&autoplay=1`, { waitUntil: "domcontentloaded", timeout: 90_000 });
  const triggerDeadline = Date.now() + 30_000;
  while (!evidence.startedAt && Date.now() < triggerDeadline) await page.waitForTimeout(250);
  if (!evidence.startedAt) throw new Error("precondition failed: no transcode/start was intercepted");
  console.log("start intercepted; waiting for the real 90s preparation deadline");
  while (Date.now() - evidence.startedAt < 100_000) {
    const observed = await page.evaluate(() => ({
      message: document.querySelector(".player-error")?.textContent || null,
      rendererNow: performance.now(), rendererWallTime: Date.now(),
      visibility: document.visibilityState, heartbeat: { ...window.__deadlineClock },
      deadlineEvents: (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "prepare_deadline_fired"),
    }));
    evidence.clocks.push({ nodeTime: Date.now(), ...observed });
    evidence.deadlineEvents = observed.deadlineEvents;
    if (observed.message) { evidence.message = observed.message; evidence.elapsedMs = Date.now() - evidence.startedAt; break; }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  await page.waitForTimeout(1_000);
  evidence.passed = evidence.elapsedMs >= 85_000 && evidence.elapsedMs <= 95_000
    && evidence.failedRequests.some((event) => /abort|cancel/i.test(event.error || ""))
    && evidence.deadlineEvents.length === 1
    && evidence.deadlineEvents[0].value >= 90_000 && evidence.deadlineEvents[0].value <= 95_000
    && evidence.message?.includes("准备超时")
    && evidence.starts === 1 && evidence.errors.length === 0;
  await page.screenshot({ path: path.join(run.outDir, "deadline.png") });
} catch (error) {
  evidence.error = error.stack || String(error);
} finally {
  await browser?.close();
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify(evidence, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
  console.log(`${evidence.passed ? "PASS" : "FAIL"} preparation deadline`, JSON.stringify(evidence));
  await run.finish();
}
