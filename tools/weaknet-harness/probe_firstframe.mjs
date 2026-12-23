// 首帧时间线归因探针：区分 冷转码/缓存命中 两态，记录页面内各阶段
// 耗时（导航→meta 就绪→start 请求→attach→gate→首帧），定位主导耗时。
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const session = JSON.parse(await fs.readFile(path.join(repoRoot, ".weaknet/session.json"), "utf8"));
const base = session.base;
const cookie = session.cookie;
const bangumiId = session.items[0].id;
const outDir = path.join(repoRoot, ".weaknet/runs", process.env.WEAKNET_RUN_TAG || `ff-${Date.now()}`);
await fs.mkdir(outDir, { recursive: true });
const Mbps = (n) => Math.round(n * 1024 * 1024 / 8);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
    || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  headless: true,
});

async function measureOnce(label, { cold, mbps }) {
  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  await context.addInitScript(() => {
    try { localStorage.setItem("ab-last-throughput-kbps", "3000"); } catch { /* 忽略 */ }
  });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 40, downloadThroughput: Mbps(mbps), uploadThroughput: Mbps(mbps),
  });
  const t0 = Date.now();
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=1&file=0&autoplay=1`, { waitUntil: "commit" });
  // 轮询 first_frame，并采样各阶段事件时间戳。
  let firstFrameAt = null;
  while (Date.now() - t0 < 60_000) {
    firstFrameAt = await page.evaluate(() => {
      const events = window.__aniplayerMetrics?.events || [];
      const first = events.find((event) => event.kind === "first_frame");
      return first ? first.at : null;
    }).catch(() => null);
    if (firstFrameAt) break;
    await sleep(100);
  }
  const timeline = await page.evaluate(() => {
    const events = window.__aniplayerMetrics?.events || [];
    const session = events.find((event) => event.kind === "session_start")?.at ?? 0;
    const pick = (kind) => events.find((event) => event.kind === kind)?.at;
    const waits = events.filter((event) => event.kind === "buffer_gate_wait").map((event) => event.detail);
    return {
      sessionStart: session,
      sourceStart: pick("source_start"),
      abrStart: pick("abr_start"),
      firstGatePass: events.find((event) => event.kind === "buffer_gate_pass")?.at,
      gateWaits: waits.slice(0, 4),
      firstFrame: events.find((event) => event.kind === "first_frame")?.at,
    };
  });
  const navToFirstFrame = firstFrameAt ? firstFrameAt - t0 : null;
  const diag = await page.evaluate(() => ({
    error: document.querySelector(".player-error")?.textContent?.trim() || "",
    loading: Boolean(document.querySelector(".player-loading")),
    src: document.querySelector("video")?.src || "",
    readyState: document.querySelector("video")?.readyState ?? -1,
    eventKinds: (window.__aniplayerMetrics?.events || []).map((event) => event.kind),
    metricsType: typeof window.__aniplayerMetrics,
    scripts: Array.from(document.querySelectorAll("script[src]")).map((node) => node.getAttribute("src")).slice(0, 4),
    hint: localStorage.getItem("ab-last-throughput-kbps"),
    mode: localStorage.getItem("ab-player-mode:97d2992cf5968a28"),
  })).catch((error) => ({ diagError: String(error) }));
  // 页面内阶段差
  const inPage = timeline.firstFrame && timeline.sessionStart ? {
    sessionToSourceStart: timeline.sourceStart ? timeline.sourceStart - timeline.sessionStart : null,
    sourceStartToGatePass: timeline.firstGatePass ? timeline.firstGatePass - timeline.sourceStart : null,
    gatePassToFirstFrame: timeline.firstFrame ? timeline.firstFrame - timeline.firstGatePass : null,
  } : null;
  console.log(`${label}: nav→firstFrame=${navToFirstFrame}ms`, JSON.stringify(inPage), "gateWaits:", timeline.gateWaits);
  console.log(`  diag:`, JSON.stringify(diag).slice(0, 400));
  await context.close();
  return { label, navToFirstFrame, inPage };
}

try {
  // 冷：清缓存 + 清进度；EP1（90s）
  for (const entry of await fs.readdir(path.join(repoRoot, ".weaknet/root/transcode-cache")).catch(() => [])) {
    await fs.rm(path.join(repoRoot, ".weaknet/root/transcode-cache", entry), { recursive: true, force: true });
  }
  await fetch(`${base}/api/v1/watch-progress`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", Cookie: "ab_monitor_session=" + cookie },
    body: JSON.stringify({ bangumi_id: bangumiId, episode: 1, file: 0, position: 0, duration: 0 }),
  });
  const cold = await measureOnce("cold-3M", { cold: true, mbps: 3 });

  // 缓存命中：不清缓存再跑一次（同 key 命中已完成的转码）。
  const cached = await measureOnce("cached-3M", { cold: false, mbps: 3 });

  await fs.writeFile(path.join(outDir, "ff-timeline.json"), JSON.stringify({ cold, cached }, null, 2));
} finally {
  await browser.close();
}
