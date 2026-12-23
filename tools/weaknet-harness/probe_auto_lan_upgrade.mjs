// Real-browser regression for production's fixed-profile auto mode.
// Start once with a deliberately low saved hint (p360), then prove that
// the next session starts in HD using saved measurements without interrupting either session.
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";

const { chromium } = createRequire(import.meta.url)("playwright");
const run = await beginRun("probe_auto_lan_upgrade");
const { base, cookie, items } = run.session;
const bangumiId = items[0].id;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const request = async (url, init = {}) => {
  const response = await fetch(base + url, {
    ...init,
    headers: { "Content-Type": "application/json", Cookie: `ab_monitor_session=${cookie}`, ...(init.headers || {}) },
  });
  const body = await response.json();
  if (!response.ok) throw new Error(`HTTP ${response.status} ${url}`);
  return body;
};

let browser;
try {
  const { user } = await request("/api/v1/auth/state");
  await request("/api/v1/watch-progress", {
    method: "PUT",
    body: JSON.stringify({ bangumi_id: bangumiId, episode: 2, file: 0, position: 0, duration: 0, revision: Date.now() }),
  });
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"],
  });
  const context = await browser.newContext();
  await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  await context.addInitScript(({ userId }) => {
    localStorage.setItem(`ab-player-mode:${userId}`, "auto");
    const connection = navigator.connection || {};
    const network = `${connection.type || ""}:${connection.effectiveType || ""}:${connection.downlink || ""}:${Boolean(connection.saveData)}`;
    if (!localStorage.getItem("ab-player-throughput-v1")) localStorage.setItem("ab-player-throughput-v1", JSON.stringify({ kbps: 900, at: Date.now(), network }));
  }, { userId: user.id });
  const page = await context.newPage();
  const pageErrors = [];
  const starts = [];
  page.on("pageerror", (error) => pageErrors.push(error.stack || String(error)));
  page.on("request", (requestValue) => {
    if (!requestValue.url().includes("/api/transcode/start")) return;
    try { starts.push(JSON.parse(requestValue.postData() || "{}")); } catch { starts.push({ parseError: true }); }
  });
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=2&file=0&autoplay=1`, {
    waitUntil: "domcontentloaded", timeout: 90_000,
  });
  await page.waitForSelector("video", { timeout: 15_000 });
  const state = () => page.evaluate(() => {
    const v = document.querySelector("video");
    return {height:v?.videoHeight, paused:v?.paused, time:v?.currentTime,
      hint: JSON.parse(localStorage.getItem("ab-player-throughput-v1") || "null"),
      events:window.__aniplayerMetrics?.events || []};
  });
  const waitPlaying = async () => {
    for(let i=0;i<120;i++) {
      const current=await state();
      if(!current.paused && current.time>2) return current;
      await sleep(500);
    }
    throw new Error("playback never advanced");
  };
  await waitPlaying();
  await sleep(15000);
  const first=await state();
  const firstStarts=starts.splice(0);
  await page.reload({waitUntil:"domcontentloaded"});
  await waitPlaying();
  await sleep(15000);
  const second=await state();
  const passed=first.height===360 && !first.paused && first.hint?.kbps>5000
    && firstStarts.length===1 && firstStarts[0].profile_id==="p360"
    && second.height===1080 && !second.paused && starts.length===1 && starts[0].profile_id==="p1080"
    && ![...first.events,...second.events].some(e=>e.kind==="profile_upgrade") && pageErrors.length===0;
  const result={passed,first,second,firstStarts,starts,pageErrors};
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify(result, null, 2));
  await page.screenshot({ path: path.join(run.outDir, "auto-upgraded.png") });
  console.log(`${passed ? "PASS" : "FAIL"} fixed auto starts once; next session uses saved LAN throughput — ${JSON.stringify(result)}`);
  await context.close();
  await run.finish();
  process.exitCode = passed ? 0 : 1;
} catch (error) {
  console.error(error);
  await run.release();
  process.exitCode = 1;
} finally {
  await browser?.close().catch(() => undefined);
}
