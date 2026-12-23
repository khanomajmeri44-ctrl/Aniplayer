// 缓冲门槛页面链路探针（审查复现场景的真实页面验证）。
//
// 验证 WatchPage → bufferGateAllows 的参数转换链路，而非 helper 手工传参：
//  A. 冷转码从 0（EP4 900s）：前沿 ~10s、位置 ~8s、ahead ~2s 时
//     旧行为是 tail-short allowed=true（用前沿当片尾），修复后必须
//     等待 reason=encoding-ongoing，且编码中绝不出现 tail-short 放行。
//  B. 非零起点转码（页面滑条 seek 到 600 → compatiblePlayback →
//     sourceStart≈600）：同链路下坐标换算正确（前沿绝对 = sourceStart
//     + 局部前沿），编码中同样不放行。
//  C. 编码完成/真实片尾（EP1 90s 全量转码完成后滑条 seek 到尾部）：
//     tail-short 只在真实片尾且 ahead>0 时放行。
//
// 页面链路证据来源：window.__aniplayerMetrics 的 buffer_gate_* 事件
// （WatchPage 自己计算 gate 结果并记录 reason=）+ 服务端
// /api/transcode/active 的 transcoded_until（绝对坐标）。源时长取自
// /api/video/meta——与页面 metaDurationRef 相同的数据源。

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
const outDir = path.join(repoRoot, ".weaknet/runs", process.env.WEAKNET_RUN_TAG || `gate-${Date.now()}`);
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
  for (let i = 0; i < 40 && (await activeTranscodes()).length > 0; i += 1) {
    await sleep(250);
  }
}

async function clearTranscodeCache() {
  const cacheDir = path.join(repoRoot, ".weaknet/root/transcode-cache");
  for (const entry of await fs.readdir(cacheDir).catch(() => [])) {
    await fs.rm(path.join(cacheDir, entry), { recursive: true, force: true });
  }
}

async function resetProgress(episode) {
  const { ok, status } = await http("/api/v1/watch-progress", {
    method: "PUT",
    body: JSON.stringify({ bangumi_id: bangumiId, episode, file: 0, position: 0, duration: 0 }),
  });
  if (!ok) throw new Error(`resetProgress(${episode}) HTTP ${status}`);
}

/** 与页面 metaDurationRef 相同的数据源：/api/video/meta 的 duration。 */
async function episodeDuration(episode) {
  const { ok, payload } = await http(`/api/video/meta?bangumi_id=${bangumiId}&episode=${episode}&file=0`);
  if (!ok) throw new Error(`video/meta HTTP ${JSON.stringify(payload).slice(0, 200)}`);
  const duration = Number(payload?.duration || 0);
  if (!(duration > 0)) throw new Error(`video/meta returned no duration: ${JSON.stringify(payload).slice(0, 200)}`);
  return duration;
}

async function newPage(browser) {
  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  const page = await context.newPage();
  page.__errors = [];
  page.on("pageerror", (error) => page.__errors.push(String(error)));
  page.__cdp = await context.newCDPSession(page);
  await page.__cdp.send("Network.enable");
  return page;
}

async function openWatch(page, episode, extra = "") {
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=${episode}&file=0&autoplay=1${extra}`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("video", { timeout: 15_000 });
}

async function snapshot(page) {
  return page.evaluate(() => {
    const videos = Array.from(document.querySelectorAll("video"));
    const video = videos[0];
    const metrics = window.__aniplayerMetrics;
    const all = (metrics?.events || []);
    const gateEvents = all.filter((event) => event.kind.startsWith("buffer_gate_"));
    const sourceStart = all.filter((event) => event.kind === "source_start").at(-1)?.value ?? 0;
    const quality = video?.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
    let ahead = 0;
    if (video) {
      const buffered = video.buffered;
      const current = video.currentTime;
      for (let i = 0; i < buffered.length; i += 1) {
        if (current >= buffered.start(i) - 0.25 && current <= buffered.end(i)) {
          ahead = Math.max(0, buffered.end(i) - current);
          break;
        }
      }
    }
    return {
      episode: new URLSearchParams(location.search).get("episode") || "?",
      videoCount: videos.length,
      allCurrents: videos.map((node) => Number(node.currentTime.toFixed(2))),
      sliders: document.querySelectorAll('input[aria-label="播放进度"]').length,
      sourceStart,
      localTime: video?.currentTime ?? 0,
      videoDuration: video ? Number(video.duration || 0) : 0,
      readyState: video?.readyState ?? 0,
      playbackRate: video?.playbackRate ?? 1,
      ahead,
      paused: video?.paused ?? true,
      decodedFrames: quality ? quality.totalVideoFrames : 0,
      // 计数游标：调用方用它做增量去重，事件流是累积的。
      gateCursor: gateEvents.length,
      gateEvents: gateEvents.map((event) => ({ kind: event.kind, value: event.value, detail: event.detail || "" })),
      firstFrame: all.some((event) => event.kind === "first_frame"),
    };
  });
}

/** 定长窗口采样；每条样本只带 startCursor 之后新增的 gate 事件。 */
async function sampleWindow(page, durationMs, intervalMs = 250, startCursor = null) {
  const samples = [];
  let seen = startCursor ?? 0;
  const start = Date.now();
  while (Date.now() - start < durationMs) {
    const snap = await snapshot(page);
    const actives = await activeTranscodes().catch(() => []);
    const frontier = actives.length ? Number(actives[0].transcoded_until || 0) : null;
    samples.push({
      ...snap,
      gateEvents: snap.gateEvents.slice(seen),
      gateCursor: undefined,
      frontierAbsolute: frontier,
      at: Date.now() - start,
    });
    seen = snap.gateCursor;
    await sleep(intervalMs);
  }
  return samples;
}

async function sampleUntil(page, predicate, timeoutMs, intervalMs = 250) {
  const samples = [];
  let seen = 0;
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const snap = await snapshot(page);
    const actives = await activeTranscodes().catch(() => []);
    const frontier = actives.length ? Number(actives[0].transcoded_until || 0) : null;
    const sample = {
      ...snap,
      gateEvents: snap.gateEvents.slice(seen),
      gateCursor: undefined,
      frontierAbsolute: frontier,
      at: Date.now() - start,
    };
    seen = snap.gateCursor;
    samples.push(sample);
    if (predicate(sample)) break;
    await sleep(intervalMs);
  }
  return samples;
}

/** 页面滑条 seek：走 WatchPage commitSeek → seek() → compatiblePlayback 链。 */
async function sliderSeek(page, absoluteSeconds) {
  const slider = page.locator('input[aria-label="播放进度"]');
  await slider.focus();
  await slider.fill(String(absoluteSeconds));
  await page.waitForTimeout(120);
  await slider.press("ArrowRight"); // onKeyUp → commitSeek(value)
}

const newGateEvents = (samples) => samples.flatMap((sample) => sample.gateEvents);
const encodingPassViolations = (samples, contentDuration) => {
  // 每条 pass 只与"记录它时"的样本前沿配对（增量事件），避免累积错配。
  const violations = [];
  let encodingSeen = false;
  for (const sample of samples) {
    if (sample.frontierAbsolute !== null && sample.frontierAbsolute < contentDuration - 0.5) encodingSeen = true;
    for (const event of sample.gateEvents) {
      const encodingNow = sample.frontierAbsolute !== null && sample.frontierAbsolute < contentDuration - 0.5;
      if (event.kind === "buffer_gate_pass" && encodingNow && event.detail.includes("tail-short")) {
        violations.push(event);
      }
    }
  }
  return { violations, encodingSeen };
};

// ── 探针 A：冷转码从 0（EP4 900s，审查复现场景）────────────────────
async function probeA(browser) {
  await stopAllLeases();
  await clearTranscodeCache();
  await resetProgress(4);
  const contentDuration = await episodeDuration(4);
  check("A0: EP4 源时长 900s（/api/video/meta 与页面同源）", contentDuration > 899, { contentDuration });

  const page = await newPage(browser);
  // 轻度限速让 ahead 稳定小于门槛（复现"前沿 10s / ahead 2s"窗口）。
  await page.__cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 60, downloadThroughput: Mbps(2.5), uploadThroughput: Mbps(2.5),
  });
  await openWatch(page, 4);
  const samples = await sampleWindow(page, 45_000);
  await fs.writeFile(path.join(outDir, "probeA-samples.json"), JSON.stringify(samples, null, 2));

  const events = newGateEvents(samples);
  const encodingWaits = events.filter((event) => event.kind === "buffer_gate_wait" && event.detail.includes("reason=encoding-ongoing"));
  check("A1: 编码中出现 encoding-ongoing 等待（前沿≠片尾已传入链路）", encodingWaits.length > 0, { count: encodingWaits.length });

  const { violations, encodingSeen } = encodingPassViolations(samples, contentDuration);
  check("A2: 采样窗口内编码确实进行中（断言非空转）", encodingSeen, {});
  check("A3: 编码中无 tail-short 放行（旧行为已根除）", violations.length === 0, { violations });

  // 编码中放行的门槛必须 >= 常规 3s（旧 bug 会以 tailRequired≈2 放行）。
  const smallPasses = events.filter((event) => {
    if (event.kind !== "buffer_gate_pass") return false;
    const required = Number(event.value);
    return required > 0 && required < 3;
  });
  check("A4: 无小于 3s 门槛的放行（无前沿当片尾的小门槛）", smallPasses.length === 0, { smallPasses });

  const last = samples.at(-1);
  const decoding = last && last.firstFrame && last.decodedFrames > 0 && !last.paused;
  check("A5: 冷转码最终起播（首帧+持续解码）", Boolean(decoding), {
    firstFrame: last?.firstFrame, decodedFrames: last?.decodedFrames, paused: last?.paused,
  });
  check("A6: 无页面错误", page.__errors.length === 0, { errors: page.__errors });
  await page.close();
}

// ── 探针 B：非零起点转码（滑条 seek 600 → compatiblePlayback）───────
async function probeB(browser) {
  await stopAllLeases();
  await clearTranscodeCache();
  await resetProgress(4);
  const contentDuration = await episodeDuration(4);

  const page = await newPage(browser);
  await page.__cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 60, downloadThroughput: Mbps(2.5), uploadThroughput: Mbps(2.5),
  });
  await openWatch(page, 4);
  // 等首轮起播后，通过页面滑条 seek 到 600s（远超前沿）。
  await sampleUntil(page, (sample) => sample.firstFrame && sample.decodedFrames > 0, 60_000);
  await sliderSeek(page, 600);

  // seek 后固定采样 75 秒：覆盖停旧任务 + 从 600 重转 + 门槛放行全过程。
  const samples = await sampleWindow(page, 75_000);
  await fs.writeFile(path.join(outDir, "probeB-samples.json"), JSON.stringify(samples, null, 2));

  const finalStart = samples.at(-1)?.sourceStart ?? 0;
  check("B0: seek 后 sourceStart≈600（非零起点转码生效）", finalStart >= 590 && finalStart <= 630, { sourceStart: finalStart });

  const events = newGateEvents(samples);
  const encodingWaits = events.filter((event) => event.kind === "buffer_gate_wait" && event.detail.includes("reason=encoding-ongoing"));
  check("B1: 非零起点编码中出现 encoding-ongoing 等待", encodingWaits.length > 0, { count: encodingWaits.length });

  const { violations, encodingSeen } = encodingPassViolations(samples, contentDuration);
  check("B2: 采样窗口内编码确实进行中", encodingSeen, {});
  check("B3: 非零起点编码中无 tail-short 放行", violations.length === 0, { violations });

  const last = samples.at(-1);
  // 起播证据：任一采样在新起点推进 ≥2s 且解码 ≥40 帧（限速下编码
  // 追赶可能触发程序保持暂停——那是门槛的正常行为，不算失败）。
  let playedAtNewStart = samples.some((sample) =>
    sample.sourceStart >= 590 && sample.localTime > 2 && sample.decodedFrames > 40);
  let nudged = false;
  if (!playedAtNewStart) {
    // headless 媒体时钟怪癖同探针 C：点击补手势后补采样。
    await page.evaluate(() => document.querySelector("video")?.click());
    nudged = true;
    const nudgeSamples = await sampleWindow(page, 10_000, 250);
    samples.push(...nudgeSamples);
    playedAtNewStart = samples.some((sample) =>
      sample.sourceStart >= 590 && sample.localTime > 2 && sample.decodedFrames > 40);
  }
  check("B4: 在新起点 ~600s 起播并解码", playedAtNewStart, {
    sourceStart: finalStart, lastLocal: last?.localTime, lastDecoded: last?.decodedFrames, nudged,
  });
  check("B5: 无页面错误", page.__errors.length === 0, { errors: page.__errors });
  await page.close();
}

// ── 探针 C：编码完成/真实片尾（EP1 90s，全量转码完成后滑条 seek 尾部）──
async function probeC(browser) {
  await stopAllLeases();
  await clearTranscodeCache();
  await resetProgress(1);
  const contentDuration = await episodeDuration(1);

  const page = await newPage(browser);
  await openWatch(page, 1);
  // 等转码完全到达片尾（90s 文件编码远快于实时）。EVENT HLS 的
  // video.duration 即编码前沿：到达 90 表示 ENDLIST 已写入（编码完成）。
  // 断言仍停留在第 1 集：两集都是 90s，片尾自动连播会切到第 2 集，
  // 把后续的尾段 seek 污染成"新集冷启动"。
  const samples = await sampleUntil(page,
    (sample) => sample.episode === "1"
      && sample.videoDuration >= contentDuration - 0.5 && sample.decodedFrames > 0,
    150_000);
  const frontier = samples.at(-1)?.videoDuration ?? 0;
  check("C0: EP1 编码到达真实片尾", frontier >= contentDuration - 0.5, { frontier, contentDuration });

  // 滑条 seek 到真实尾部（片尾前 1.5s）。注意：这里不做程序化 pause——
  // headless Chrome 下 pause→seek→play 会让媒体时钟停在 seek 点
  // （rs=4、paused=false 但不推进），干扰观察。C0 命中时 EP1 还在
  // ~15s，距片尾自动连播有 ~75s 余量，seek 立即执行即可。
  // 只统计 seek 提交之后的门槛事件（会话历史旧事件不参与断言）。
  const seekCursor = await page.evaluate(() => (window.__aniplayerMetrics?.events || [])
    .filter((event) => event.kind.startsWith("buffer_gate_")).length);
  await sliderSeek(page, contentDuration - 1.5);
  const tailSamples = await sampleWindow(page, 15_000, 250, seekCursor);
  await fs.writeFile(path.join(outDir, "probeC-tail-samples.json"), JSON.stringify(tailSamples, null, 2));
  const tailPasses = newGateEvents(tailSamples).filter((event) => event.kind === "buffer_gate_pass");
  const tailShortPasses = tailPasses.filter((event) => event.detail.includes("tail-short"));
  // 合法终态二选一：
  //  a) 目标已缓冲 → 原生 seek 直接播，门槛无需介入（无事件），
  //     证据是媒体位置推进越过 89s（真实片尾前 1s）；
  //  b) 数据未就绪 → 门槛以 tail-short 放行（ahead>0、要求=剩余量）。
  const playedThroughTail = tailSamples.some((sample) => sample.localTime > contentDuration - 1);
  let nudged = false;
  if (!tailShortPasses.length && !playedThroughTail) {
    // headless Chrome 已知怪癖：seek 落在已缓冲区间时 play() 偶发
    // 不启动媒体时钟（rs=4、paused=false 但不推进）。点击视频补一个
    // 真实手势再观察 6s——仍无证据才算失败。
    await page.evaluate(() => document.querySelector("video")?.click());
    nudged = true;
    const nudgeSamples = await sampleWindow(page, 6_000, 250, seekCursor);
    tailSamples.push(...nudgeSamples);
  }
  const playedThroughTail2 = tailSamples.some((sample) => sample.localTime > contentDuration - 1);
  check("C1: 真实片尾可播（tail-short 放行或已缓冲直接播）",
    tailShortPasses.length > 0 || playedThroughTail || playedThroughTail2,
    { tailShort: tailShortPasses.length, playedThroughTail: playedThroughTail || playedThroughTail2, nudged, passes: tailPasses });
  await page.close();
}

const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
    || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  headless: true,
});
const only = (process.env.WEAKNET_PROBES || "ABC").toUpperCase();
try {
  if (only.includes("A")) await probeA(browser);
  if (only.includes("B")) await probeB(browser);
  if (only.includes("C")) await probeC(browser);
} finally {
  await browser.close().catch(() => undefined);
  await stopAllLeases().catch(() => undefined);
}

const failed = results.filter((row) => !row.passed);
await fs.writeFile(path.join(outDir, "probe-results.json"), JSON.stringify({ results, failed: failed.length }, null, 2));
console.log(`\n${results.length - failed.length}/${results.length} checks passed — artifacts: ${outDir}`);
process.exit(failed.length > 0 ? 1 : 0);
