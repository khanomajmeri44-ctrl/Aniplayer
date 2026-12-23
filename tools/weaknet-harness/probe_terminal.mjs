// 恢复终止态（givenUp/quota）的集成层验证（审查五：终止后多次
// online/可见性不调 startLoad，用户重试后才恢复）。
//
// 注入持续的额度耗尽 429（[AB-ERROR:quota-exhausted] 机器码）：
//   hls fatal → classify → controller.handleFatal → quota 分支 →
//   endEpisode + givenUp=true → 页面显示错误与重试按钮。
// 终止态下：
//   - 连发 5 次 online 事件 + visibilitychange → 不得出现
//     hls_resume_after_offline（startLoad 标记）或新的 source_start；
//   - 点击"重试兼容播放"→ 允许恢复（新控制器/新预算）→ 起播。

import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const run = await beginRun("probe_terminal");
const { session, outDir } = run;
const base = session.base;
const cookie = session.cookie;
const bangumiId = session.items[0].id;
process.once("uncaughtException", async (error) => { console.error(error); await run.release(); process.exit(1); });
process.once("unhandledRejection", async (error) => { console.error(error); await run.release(); process.exit(1); });

const Mbps = (n) => Math.round(n * 1_000_000 / 8);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const http = async (pathName, init = {}) => {
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(`${base}${pathName}`, {
        ...init,
        headers: { "Content-Type": "application/json", Cookie: "ab_monitor_session=" + cookie, ...(init.headers || {}) },
      });
      const text = await response.text();
      let payload = null;
      try { payload = JSON.parse(text); } catch { payload = text; }
      return { status: response.status, ok: response.ok, payload };
    } catch (error) {
      lastError = error;
      await sleep(500);
    }
  }
  throw lastError;
};

const results = [];
function check(name, passed, evidence) {
  results.push({ name, passed, evidence });
  console.log(`${passed ? "PASS" : "FAIL"} ${name}${evidence ? ` — ${JSON.stringify(evidence)}` : ""}`);
}

async function resetProgress(episode) {
  const { ok, status } = await http("/api/v1/watch-progress", {
    method: "PUT",
    body: JSON.stringify({ bangumi_id: bangumiId, episode, file: 0, position: 0, duration: 0 }),
  });
  if (!ok) throw new Error(`resetProgress HTTP ${status}`);
}

const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
    || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  headless: true,
});
try {
  await resetProgress(3);
  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.stack || String(error)));

  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 40, downloadThroughput: Mbps(8), uploadThroughput: Mbps(8),
  });

  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=3&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("video", { timeout: 15_000 });

  // 等首轮起播解码（HEVC → master HLS 转码）。
  const decoding = async () => page.evaluate(() => {
    const video = document.querySelector("video");
    const quality = video?.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
    return { decoded: quality ? quality.totalVideoFrames : 0, paused: video?.paused ?? true };
  });
  let state = await decoding();
  for (let i = 0; i < 240 && !(state.decoded > 30 && !state.paused); i += 1) {
    if (i === 12) await page.evaluate(() => document.querySelector("video")?.click());
    state = await decoding();
    await sleep(500);
  }
  check("T0: 首轮起播解码", state.decoded > 30 && !state.paused, state);

  // 注入持续的额度耗尽 429（分片 + 清单都拦）。
  let injected = 0;
  await page.route("**/seg_*.ts", (route) => {
    injected += 1;
    route.fulfill({
      status: 429,
      headers: { "retry-after": "1", "x-ab-error": "rate-limited" },
      body: "[AB-ERROR:quota-exhausted] 今日流量额度已用完，请联系管理员调整额度",
    });
  });

  // 等控制器进入终止态：错误横幅出现（onGiveUp/兜底错误信息）。
  let errorShown = false;
  for (let i = 0; i < 120 && !errorShown; i += 1) {
    errorShown = await page.evaluate(() => Boolean(document.querySelector(".player-error")));
    if (!errorShown) await sleep(500);
  }
  const fatalEvents = await page.evaluate(() => (window.__aniplayerMetrics?.events || [])
    .filter((event) => ["hls_fatal", "hls_nonfatal", "hls_resume_after_offline", "recovery_retry", "online", "offline"].includes(event.kind))
    .map((event) => ({ kind: event.kind, detail: event.detail || "" })));
  await fs.writeFile(path.join(outDir, "fatal-events.json"), JSON.stringify(fatalEvents, null, 2));
  check("T1: 额度耗尽进入终止态（错误横幅+重试按钮）", errorShown, { injected429: injected, fatalCount: fatalEvents.filter((row) => row.kind === "hls_fatal").length });

  const metricsAfterTerminal = await page.evaluate(() => {
    const events = window.__aniplayerMetrics?.events || [];
    return {
      at: Date.now(),
      resumes: events.filter((event) => event.kind === "hls_resume_after_offline").length,
      sourceStarts: events.filter((event) => event.kind === "source_start").length,
    };
  });

  // 终止态下连发 online/visibility 事件（模拟反复断网重连/切标签页）。
  for (let round = 0; round < 5; round += 1) {
    await page.evaluate(() => {
      window.dispatchEvent(new Event("online"));
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("online"));
    });
    await sleep(600);
  }
  await sleep(2_000);

  const metricsAfterEvents = await page.evaluate(() => {
    const events = window.__aniplayerMetrics?.events || [];
    return {
      resumes: events.filter((event) => event.kind === "hls_resume_after_offline").length,
      sourceStarts: events.filter((event) => event.kind === "source_start").length,
      rebuilds: events.filter((event) => event.kind === "room_rebuild").length,
    };
  });
  check("T2: 终止态下 online/可见性不触发 startLoad/重建", metricsAfterEvents.resumes === metricsAfterTerminal.resumes
    && metricsAfterEvents.sourceStarts === metricsAfterTerminal.sourceStarts,
    { before: metricsAfterTerminal, after: metricsAfterEvents });

  // 停止注入，用户显式重试（错误横幅按钮 → compatiblePlayback 新预算）。
  await page.unroute("**/seg_*.ts");
  const retryClicked = await page.evaluate(() => {
    const button = Array.from(document.querySelectorAll(".player-error button"))
      .find((node) => node.textContent?.includes("重试兼容播放"));
    if (!button) return false;
    button.click();
    return true;
  });
  check("T3: 重试按钮可见并可点击", retryClicked, {});

  // 重试后：新 start → source_start 再次记录 → 恢复解码。
  let resumed = { sourceStarts: 0, decoded: 0 };
  for (let i = 0; i < 120; i += 1) {
    resumed = await page.evaluate(() => {
      const events = window.__aniplayerMetrics?.events || [];
      const video = document.querySelector("video");
      const quality = video?.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
      return {
        sourceStarts: events.filter((event) => event.kind === "source_start").length,
        decoded: quality ? quality.totalVideoFrames : 0,
      };
    });
    if (resumed.sourceStarts > metricsAfterEvents.sourceStarts && resumed.decoded > 30) break;
    await sleep(500);
  }
  check("T4: 用户重试后恢复（新 start + 解码推进）",
    resumed.sourceStarts > metricsAfterEvents.sourceStarts && resumed.decoded > 30, resumed);

  check("T5: 无页面错误（pageerror）", pageErrors.length === 0, { errors: pageErrors });

  await page.screenshot({ path: path.join(outDir, "terminal-recovered.png") });
  await context.close();
} finally {
  await browser.close().catch(() => undefined);
}

const failed = results.filter((row) => !row.passed);
await fs.writeFile(path.join(outDir, "probe-results.json"), JSON.stringify({ results, failed: failed.length }, null, 2));
console.log(`\n${results.length - failed.length}/${results.length} checks passed — artifacts: ${outDir}`);
await run.finish();
process.exit(failed.length > 0 ? 1 : 0);
