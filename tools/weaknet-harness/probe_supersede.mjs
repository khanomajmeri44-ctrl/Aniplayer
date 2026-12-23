// supersede stop 决策的端到端时序回归 v4（审查：断言实际 stop 请求与槽位）。
//
// 页面里"A 晚到"的可观察窗口是轮询唤醒：attempt2(A) 的循环 =
// fetch 状态 → sleep(450ms) → 检查 attemptCanceled → fetch…。
// 关键时序（相位锁定）：
//   1. seek 600 → A: start(K600) 返回，进入轮询（status 被 route 延迟
//      +300ms，方便观察相位）。
//   2. A 的第一次 status 响应到达页面 → A 立刻进入 450ms sleep。
//   3. 此刻发起 seek 700：B 的 commitSeek 防抖 220ms + start 往返
//      ~60ms → K700 的响应在 ~+280ms 登记 newestStartedLeaseKey。
//   4. A 在 +450ms 醒来：canceled 且 newest/active=K700 ≠ K600 →
//      决策发 stop(K600)（不同 key 及时释放，服务端持有计数保证
//      其他观众共享 K600 不受影响）。
//
// 断言（基于捕获的真实请求 + /api/transcode/active 槽位）：
//   S1 A/B start 都发出且有 key；
//   S2 stop(K600) 出现且携带本会话 client_id；
//   S3 绝无 stop(K700)；
//   S4 最终槽位收敛为 1（=K700）；
//   S5 播放推进到 ~700s；
//   S6 无页面错误。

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
const outDir = path.join(repoRoot, ".weaknet/runs", process.env.WEAKNET_RUN_TAG || `supersede-${Date.now()}`);
await fs.mkdir(outDir, { recursive: true });

const Mbps = (n) => Math.round(n * 1024 * 1024 / 8);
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

async function activeTranscodes() {
  const { ok, payload } = await http("/api/transcode/active");
  return ok ? (payload.items || []) : [];
}

async function stopAllLeases() {
  for (const row of await activeTranscodes()) {
    await http("/api/transcode/stop", {
      method: "POST",
      body: JSON.stringify({ key: row.key, client_id: `probe-teardown-${Date.now()}` }),
    });
  }
  for (let i = 0; i < 40 && (await activeTranscodes()).length > 0; i += 1) await sleep(250);
}

async function clearTranscodeCache() {
  // force:true 会吞掉删除失败（与刚被杀的 ffmpeg 竞态写回）——清完必须
  // 复核目录真的空了；不空则再停一轮租约后重试（缓存不冷会让探针的
  // "编码中轮询"阶段被 ready=true 跳过）。
  const cacheDir = path.join(repoRoot, ".weaknet/root/transcode-cache");
  for (let attempt = 0; attempt < 4; attempt += 1) {
    for (const entry of await fs.readdir(cacheDir).catch(() => [])) {
      await fs.rm(path.join(cacheDir, entry), { recursive: true, force: true });
    }
    const leftover = await fs.readdir(cacheDir).catch(() => []);
    if (leftover.length === 0) return;
    await stopAllLeases();
    await sleep(1_000);
  }
  const leftover = await fs.readdir(cacheDir).catch(() => []);
  if (leftover.length > 0) throw new Error(`transcode cache not cold: ${leftover.length} entries remain`);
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
  await stopAllLeases();
  await clearTranscodeCache();
  await resetProgress(4);

  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  // 记录页面内所有 fetch 调用（区分"fetch 被调用但对 CDP 不可见"与"从未调用"）。
  await context.addInitScript(() => {
    window.__fetchLog = [];
    const original = window.fetch.bind(window);
    window.fetch = (...args) => {
      try {
        const url = typeof args[0] === "string" ? args[0] : String(args[0]?.url || "");
        window.__fetchLog.push({ at: Date.now(), url: String(url), keepalive: Boolean(args[1]?.keepalive), method: args[1]?.method || "GET" });
      } catch { /* 忽略 */ }
      return original(...args);
    };
  });
  await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  const page = await context.newPage();
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(String(error)));

  // 请求时间线（审查八：原始产物落盘）。
  const timeline = { starts: [], startResponses: [], stops: [], statusResponses: [], statusRequests: 0 };
  const baseAt = Date.now();
  const slowStatusKey = { value: null }; // A 的 key 运行期才可知。
  page.on("request", (request) => {
    const url = request.url();
    if (url.includes("/api/transcode/start")) {
      const body = request.postDataJSON() || {};
      timeline.starts.push({ at: Date.now() - baseAt, startTime: Number(body.start_time), clientId: body.client_id });
    }
    if (url.includes("/api/transcode/stop")) {
      const body = request.postDataJSON() || {};
      timeline.stops.push({ at: Date.now() - baseAt, key: String(body.key || ""), clientId: String(body.client_id || "") });
    }
    if (url.includes("/api/transcode/status")) {
      timeline.statusRequests = (timeline.statusRequests || 0) + 1;
    }
    if (url.includes("/api/transcode")) {
      timeline.allTranscodeRequests = timeline.allTranscodeRequests || [];
      timeline.allTranscodeRequests.push({ at: Date.now() - baseAt, url: url.replace(base, ""), method: request.method() });
    }
  });
  page.on("response", async (response) => {
    const url = response.url();
    if (url.includes("/api/transcode/status")) {
      const key = new URL(url).searchParams.get("key") || "";
      timeline.statusResponses.push({ at: Date.now() - baseAt, key });
    }
    // 只读旁路：记录 start 响应体（不拦截，不影响页面）。
    if (url.includes("/api/transcode/start")) {
      try {
        const body = await response.json();
        timeline.startResponses.push({ at: Date.now() - baseAt, ready: body.ready, status: body.status, key: String(body.key || "") });
      } catch { /* 忽略 */ }
    }
  });
  // A 的 status 轮询 +300ms：拉宽"响应已到、A 还在 sleep"的可观察窗口。
  await page.route("**/api/transcode/status**", async (route) => {
    const key = new URL(route.request().url()).searchParams.get("key") || "";
    if (slowStatusKey.value && key === slowStatusKey.value) await sleep(300);
    await route.continue().catch(() => undefined);
  });
  // start 响应不拦截（route.fulfill 回放会破坏页面的 fetch 续接）：
  // key→start_time 映射改为从服务端 status 文件读取。

  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  cdp.on("Network.requestWillBeSent", (event) => {
    const url = event.request?.url || "";
    if (url.includes("/api/transcode/stop")) {
      timeline.cdpStops = (timeline.cdpStops || 0) + 1;
      timeline.stops.push({
        at: Date.now() - baseAt,
        key: (() => { try { return String(JSON.parse(event.request.postData || "{}").key || ""); } catch { return ""; } })(),
        clientId: (() => { try { return String(JSON.parse(event.request.postData || "{}").client_id || ""); } catch { return ""; } })(),
        via: "cdp",
      });
    }
  });
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 40, downloadThroughput: Mbps(3), uploadThroughput: Mbps(3),
  });

  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=4&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("video", { timeout: 15_000 });

  // 等 attempt1（K0，start_time=0）起播。
  let firstFrame = false;
  for (let i = 0; i < 120 && !firstFrame; i += 1) {
    firstFrame = await page.evaluate(() => (window.__aniplayerMetrics?.events || []).some((event) => event.kind === "first_frame"));
    if (!firstFrame) await sleep(500);
  }
  check("S0: 首轮起播（attempt1 = K0）", firstFrame, {});

  const slider = page.locator('input[aria-label="播放进度"]');
  const seekViaSlider = async (value) => {
    await slider.focus();
    await slider.fill(String(value));
    await sleep(120);
    await slider.press("ArrowRight");
  };

  // attempt2(A)：seek 600 → compatiblePlayback → 冷启动 K600 → 轮询。
  // （缓存已被 clearTranscodeCache 强制清空；服务端 start_time 取整，
  // 小数抖动不会生成新 key。）
  const jitterA = 600;
  const jitterB = 700;
  await seekViaSlider(jitterA);

  // 从服务端 status 文件读 key→start_time 映射（不拦截页面请求）。
  const keyForStart = async (target) => {
    const cacheDir = path.join(repoRoot, ".weaknet/root/transcode-cache");
    const entries = await fs.readdir(cacheDir).catch(() => []);
    for (const key of entries) {
      try {
        const status = JSON.parse(await fs.readFile(path.join(cacheDir, key, "status.json"), "utf8"));
        const startTime = Number(status?.source?.start_time ?? status?.start_time ?? NaN);
        if (Number.isFinite(startTime) && Math.abs(startTime - target) < 2) return key;
      } catch { /* 状态文件可能尚未写好 */ }
    }
    return "";
  };
  let k600 = "";
  for (let i = 0; i < 40 && !k600; i += 1) {
    k600 = await keyForStart(jitterA);
    if (!k600) await sleep(250);
  }
  slowStatusKey.value = k600;

  // 相位锁定：A 的轮询周期 = status 响应(≈330ms，含 route 延迟) + sleep(450ms)。
  // 观察到第一次 status 响应 T0 后，A 在 T0+780k 进入新的 sleep。取 k=3：
  // 在 T0+3*780+60 预填滑条后只按键——按键+防抖 220ms ≈ +280ms B 的
  // start 请求发出，~+340ms 响应登记 newest < A 的 +450ms 唤醒检查。
  let firstStatusAt = -1;
  for (let i = 0; i < 60 && firstStatusAt < 0; i += 1) {
    const row = timeline.statusResponses.find((item) => item.key === k600);
    if (row) firstStatusAt = row.at;
    else await sleep(100);
  }
  // 说明：服务端 start 会等待 ≤1.2s 的"可播 ready"（初始分片就绪），
  // 冷启动通常直接 ready 返回——A 不经过 status 轮询是正常形态。
  // supersede 的实际取消路径由 A 成功后的 active 持有 + B 的
  // leaseToRelease 承担（S3 断言），这里的相位观察仅供参考。
  console.log(`INFO A 轮询观察: firstStatusAt=${firstStatusAt >= 0 ? firstStatusAt : "无（start 直接 ready）"} k600=${k600.slice(0, 8)}`);

  // 预填 B 的目标值（commitSeek 用 keyup 时的滑条值）。
  await slider.focus();
  await slider.fill(String(jitterB));
  const now = Date.now() - baseAt;
  const nextSleepAt = firstStatusAt + 3 * 780 + 60;
  if (nextSleepAt > now) await sleep(nextSleepAt - now);
  await slider.press("ArrowRight");
  await sleep(2_000); // 覆盖 B 的往返与 A 的唤醒检查。

  // 等 K700 就绪、槽位收敛（700→900 段编码 ~30-60s）。
  let finalSlots = [];
  for (let i = 0; i < 180; i += 1) {
    finalSlots = await activeTranscodes();
    if (finalSlots.length === 1 && (!k600 || finalSlots[0]?.key !== k600)) break;
    await sleep(500);
  }
  // 页面自身的指标事件：还原 A/B 的 compatiblePlayback 走向。
  const pageMetrics = await page.evaluate(() => (window.__aniplayerMetrics?.events || [])
    .map((event) => ({ at: event.at, kind: event.kind, value: event.value, detail: event.detail || "" })));
  const fetchLog = await page.evaluate(() => (window.__fetchLog || []).filter((row) => row.url.includes("transcode")));


  const k700 = await keyForStart(jitterB);
  const sessionClientId = timeline.starts[0]?.clientId || "";
  const stopKeys = new Set(timeline.stops.map((row) => row.key));

  check("S1: A/B start 都发出且 key 可解析", k600.length === 64 && k700.length === 64,
    { k600: k600.slice(0, 8), k700: k700.slice(0, 8), startCount: timeline.starts.length, statusPolls: timeline.statusRequests });

  const wrongClientStops = timeline.stops.filter((row) => sessionClientId && row.clientId !== sessionClientId && !row.clientId.startsWith("probe-teardown"));
  check("S2: 所有 stop 都携带本会话稳定 client_id", wrongClientStops.length === 0, { wrongClientStops });

  check("S3: supersede 决策对 K600 发出了 stop（不同 key 及时释放）", Boolean(k600) && stopKeys.has(k600),
    { stopKeys: [...stopKeys].map((key) => key.slice(0, 8)), k600: k600.slice(0, 8) });

  check("S4: 绝无 stop(K700)（误释放会打断 B）", Boolean(k700) && !stopKeys.has(k700),
    { stopKeys: [...stopKeys].map((key) => key.slice(0, 8)), k700: k700.slice(0, 8) });

  check("S5: 最终槽位收敛为 1（=K700）", finalSlots.length === 1 && finalSlots[0]?.key === k700,
    { finalSlots: finalSlots.map((row) => ({ key: row.key.slice(0, 8), status: row.status })), k700: k700.slice(0, 8) });

  // 播放推进到 ~700（headless 起播抖动时点击补手势）。
  const playedAt = async () => page.evaluate(() => {
    const video = document.querySelector("video");
    const metrics = window.__aniplayerMetrics;
    const sourceStart = (metrics?.events || []).filter((event) => event.kind === "source_start").at(-1)?.value ?? 0;
    return { absolute: sourceStart + (video?.currentTime || 0), decoded: video?.getVideoPlaybackQuality?.().totalVideoFrames ?? 0 };
  });
  let state = await playedAt();
  for (let i = 0; i < 40 && !(state.absolute > 695 && state.decoded > 30); i += 1) {
    if (i === 12) await page.evaluate(() => document.querySelector("video")?.click());
    state = await playedAt();
    await sleep(500);
  }
  check("S6: 在 ~700s 新起点推进播放", state.absolute > 695 && state.decoded > 30, state);

  check("S7: 无页面错误", pageErrors.length === 0, { errors: pageErrors });

  // 鉴别：页面内直接发一次同形 stop fetch——若这里能被捕获而页面自己的
  // stop 不能，问题在页面的调用路径；若也不能，是探针环境的事件问题。
  const directStatus = await page.evaluate(async () => {
    try {
      const response = await fetch("/api/transcode/stop", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: "probe-direct-check", client_id: "probe-direct" }),
        keepalive: false,
      });
      return response.status;
    } catch (error) {
      return "err:" + String(error);
    }
  });
  await sleep(1_000);
  check("S8: 页面内直接 stop fetch 可见", timeline.stops.some((row) => row.key === "probe-direct-check"),
    { directStatus, stopCount: timeline.stops.length });
  await fs.writeFile(path.join(outDir, "requests.json"), JSON.stringify({ ...timeline, finalSlots, pageMetrics, fetchLog }, null, 2));
  await context.close();
} finally {
  await browser.close().catch(() => undefined);
  await stopAllLeases().catch(() => undefined);
}

const failed = results.filter((row) => !row.passed);
await fs.writeFile(path.join(outDir, "probe-results.json"), JSON.stringify({ results, failed: failed.length }, null, 2));
console.log(`\n${results.length - failed.length}/${results.length} checks passed — artifacts: ${outDir}`);
process.exit(failed.length > 0 ? 1 : 0);
