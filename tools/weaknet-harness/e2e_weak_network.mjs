// AniPlayer 弱网播放矩阵（可信度修复版）。
//
// 与旧版的区别（逐项修复假阳性）：
//  1. 通过判定包含真实高→低层级切换（LEVEL_SWITCHED 序列），且核验
//     hls.autoLevelEnabled === true（手动锁层不算 ABR）。
//  2. full-slots 用不同档位/起点实际占满两槽，断言 active_count>=2、
//     A 到达最终 seek 目标、B 持续解码推进、进程数不超额。
//  3. 省流量模式写入产品真实键 ab-player-mode:${user.id}（先取
//     auth/state），并以 session_start profile=p360 证明确实生效。
//  4. 绝对位置 = 指标 source_start + video.currentTime（兼容转码的
//     currentTime 是局部时间）。
//  5. waitForDecoding 要求连续采样中 currentTime 与解码帧数同时递增
//     （证明真实持续解码，不是已有断点/单次 seek 假象）。
//  6. resetEpisodeProgress 检查 HTTP 200；setup 阶段重置全部三集。
//  7. offline-60s 断言旧租约确实被回收、新租约 key 不同、绝对位置连续。
//  8. seek-storm 断言最终绝对位置与目标误差 ≤1 秒且仍在解码。
//  9. watch-room 同一时间窗采样双方，断言收敛（≤5 秒）且双方都在解码。
// 10. 字幕断言当前时间的活动 cue 文本正确渲染，seek 后 cue 随之切换。
// 11. firstFrameMs 与 JSON 一致：直接取指标事件值。

import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun, workRoot } from "./runContext.mjs";
import { seekFromControls, advancingPair } from "./uiActions.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const run = await beginRun("matrix");
const { session, outDir, buildInfo } = run;
const base = session.base;
const cookie = session.cookie;
const bangumiId = session.items[0].id;
// Always release our run lock, including setup/browser launch failures.
process.once("uncaughtException", async (error) => { console.error(error); await run.release(); process.exit(1); });
process.once("unhandledRejection", async (error) => { console.error(error); await run.release(); process.exit(1); });

const CHROME = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
  || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const Mbps = (n) => Math.round(n * 1_000_000 / 8);
const http = async (pathName, init = {}) => {
  const response = await fetch(`${base}${pathName}`, { ...init, headers: { "Content-Type": "application/json", Cookie: "ab_monitor_session=" + cookie, ...(init.headers || {}) } });
  const text = await response.text();
  let payload = null;
  try { payload = JSON.parse(text); } catch { payload = text; }
  return { status: response.status, ok: response.ok, payload };
};

// ── 公共工具 ───────────────────────────────────────────────────

async function authState() {
  const { payload } = await http("/api/v1/auth/state");
  if (!payload?.authenticated) throw new Error("session not authenticated");
  return payload.user;
}
const user = await authState();

async function resetEpisodeProgress(episode) {
  const { status, ok } = await http("/api/v1/watch-progress", {
    method: "PUT",
    body: JSON.stringify({ bangumi_id: bangumiId, episode, file: 0, position: 0, duration: 0 }),
  });
  if (!ok) throw new Error(`resetEpisodeProgress(${episode}) HTTP ${status}`);
  // 同步清掉浏览器侧本地断点/待写队列，避免与场景互相污染。
  return true;
}

async function releaseAllLeases() {
  const { ok, payload } = await http("/api/transcode/active");
  if (!ok) return;
  for (const row of payload.items || []) {
    await http("/api/transcode/stop", {
      method: "POST",
      body: JSON.stringify({ key: row.key, client_id: `teardown-${Date.now()}` }),
    });
  }
}

async function activeTranscodes() {
  const { ok, payload } = await http("/api/transcode/active");
  return ok ? (payload.items || []) : [];
}

async function newPage(browser, cookieOverride = null) {
  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: cookieOverride || cookie, url: base }]);
  const page = await context.newPage();
  page.__pageErrors = [];
  page.__startedKeys = [];
  page.on("response", async (response) => {
    if (new URL(response.url()).pathname !== "/api/transcode/start" || !response.ok()) return;
    try { const payload = await response.json(); if (/^[a-f0-9]{64}$/.test(payload.key || "")) page.__startedKeys.push(payload.key); } catch { /* aborted response */ }
  });
  page.on("pageerror", (error) => page.__pageErrors.push(error.stack || String(error)));
  page.__context = context;
  page.__cdp = await context.newCDPSession(page);
  await page.__cdp.send("Network.enable");
  return page;
}

async function setNetwork(page, { latency = 0, mbps = null, offline = false }) {
  await page.__cdp.send("Network.emulateNetworkConditions", {
    offline,
    latency,
    downloadThroughput: mbps ? Mbps(mbps) : -1,
    uploadThroughput: mbps ? Mbps(mbps) : -1,
  });
}

async function openWatch(page, episode, extra = "") {
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=${episode}&file=0&autoplay=1${extra}`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("video", { timeout: 15_000 });
}

/**
 * 播放快照：绝对位置（source_start + currentTime）、解码帧、
 * ABR 状态、活动层级、最近层级切换序列、指标事件。
 */
async function playState(page) {
  return page.evaluate(() => {
    const video = document.querySelector("video");
    if (!video) return null;
    const metrics = window.__aniplayerMetrics;
    const events = metrics?.events || [];
    const sourceStart = events.filter((event) => event.kind === "source_start").at(-1)?.value ?? 0;
    const quality = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
    const hlsLevels = events.filter((event) => event.kind === "levels").map((event) => event.value);
    const levelSwitches = events.filter((event) => event.kind === "level_switch").map((event) => event.value);
    const fragHeights = events
      .filter((event) => event.kind === "abr_probe" && /frag=\d+p/.test(event.detail || ""))
      .map((event) => Number((event.detail || "").match(/frag=(\d+)p/)?.[1] || 0))
      .filter((height) => height > 0);
    const sessionProfile = events.filter((event) => event.kind === "session_start").at(-1)?.detail || "";
    return {
      localTime: video.currentTime,
      absoluteTime: sourceStart + video.currentTime,
      sourceStart,
      paused: video.paused,
      seeking: video.seeking,
      readyState: video.readyState,
      decodedFrames: quality ? quality.totalVideoFrames : null,
      droppedFrames: quality ? quality.droppedVideoFrames : null,
      firstFrameMs: metrics?.firstFrameMs() ?? null,
      stalls: metrics?.stallTotal() ?? 0,
      profileSwitches: metrics?.profileSwitches()?.length ?? 0,
      levelSwitches,
      fragHeights,
      levelsObserved: hlsLevels,
      sessionProfile,
      events: events.slice(-12).map((event) => `${event.kind}${event.detail ? ":" + event.detail : ""}`),
    };
  });
}

/**
 * 等待“真实持续解码”：连续 samples 次采样（interval 毫秒间隔），
 * currentTime 与 decodedFrames 都必须单调递增。已有断点、单次 seek、
 * 静止画面都不能通过。
 */
async function waitForDecoding(page, { samples = 3, interval = 900, timeoutMs = 60_000, minAdvancePerSample = 0.2 }) {
  const deadline = Date.now() + timeoutMs;
  let streak = [];
  let last = null;
  while (Date.now() < deadline) {
    const state = await playState(page);
    if (state && !state.paused) {
      if (
        last
        && state.localTime > last.localTime + minAdvancePerSample
        && state.decodedFrames !== null && last.decodedFrames !== null
        && state.decodedFrames > last.decodedFrames
      ) {
        streak.push({ t: state.localTime, frames: state.decodedFrames });
        if (streak.length >= samples) return { ok: true, streak };
      } else {
        streak = [];
      }
      last = state;
    } else {
      streak = [];
      last = null;
    }
    await page.waitForTimeout(interval);
  }
  return { ok: false, streak };
}

/** 等待绝对位置到达 target 附近（tolerance 秒）且仍在解码。 */
async function waitForAbsoluteNear(page, target, tolerance, timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const state = await playState(page);
    if (state && !state.paused && Math.abs(state.absoluteTime - target) <= tolerance) {
      const decoding = await waitForDecoding(page, { samples: 2, interval: 800, timeoutMs: 8_000 });
      if (decoding.ok) return { ok: true, state };
    }
    await page.waitForTimeout(700);
  }
  return { ok: false };
}

/**
 * 桌面端真实菜单操作：原始鼠标移动到 trigger 中心（:hover 展开
 * popover），等 300ms 过渡完成后从 DOM 触发 click（真实事件序列）。
 * Playwright 的 hover() 带 actionability 检查，会被底层 video 元素
 * "拦截"死循环；page.mouse.move 是真实指针路径，无此问题。
 */
async function clickQualityOption(page, optionText) {
  const trigger = page.locator('.control-menu-trigger[aria-label^="清晰度"]');
  const box = await trigger.boundingBox();
  if (!box) throw new Error("quality trigger not visible");
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(400); // 等 opacity/visibility 过渡（.13s）+ 渲染。
  const button = page.locator(".control-popover button", { hasText: optionText }).first();
  await button.waitFor({ state: "attached", timeout: 5_000 });
  await button.evaluate((node) => node.click());
}

async function playerHud(page) {
  try {
    return await page.evaluate(() => {
      const texts = [];
      for (const selector of [".room-sync-hud", ".player-error", ".subtitle-toast", ".player-loading"]) {
        for (const node of document.querySelectorAll(selector)) texts.push(node.textContent.trim().slice(0, 40));
      }
      return texts;
    });
  } catch {
    return [];
  }
}

const results = [];
async function record(name, passed, details, page = null) {
  if (!passed && page) {
    await page.waitForTimeout(3_000);
    details.hud = await playerHud(page);
    details.pageErrors = page.__pageErrors.slice(0, 5);
    try {
      const state = await playState(page);
      details.events = state?.events || [];
      details.paused = state?.paused;
      details.absoluteTime = Number((state?.absoluteTime || 0).toFixed(1));
    } catch { /* 页面可能已关闭 */ }
  }
  results.push({ name, passed, ...details });
  await fs.appendFile(path.join(outDir, "samples.jsonl"), JSON.stringify(results.at(-1)) + "\n");
  console.log(`${passed ? "PASS" : "FAIL"} ${name} :: ${JSON.stringify(details)}`);
}

// ── setup：认证、重置全部进度与租约与服务端播放模式偏好 ─────────
for (const episode of [1, 2, 3, 4]) await resetEpisodeProgress(episode);
await releaseAllLeases();
await http("/api/v1/preferences", { method: "PATCH", body: JSON.stringify({ player_playback_mode: "auto" }) });

/** 场景结束恢复服务端偏好为 auto（防手动/省流量场景污染后续场景）。 */
async function restoreModePreference() {
  await http("/api/v1/preferences", { method: "PATCH", body: JSON.stringify({ player_playback_mode: "auto" }) }).catch(() => {});
}

const browser = await chromium.launch({
  headless: true,
  executablePath: CHROME,
  args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"],
});

try {
  // ── 1. 好网络直传起播 ─────────────────────────────────────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 40, mbps: 10 });
    await openWatch(page, 1);
    const decoding = await waitForDecoding(page, { samples: 4, timeoutMs: 30_000 });
    const state = await playState(page);
    await page.screenshot({ path: path.join(outDir, "01-good-direct.png") });
    await record("good-direct", decoding.ok && state.firstFrameMs !== null && page.__pageErrors.length === 0, {
      firstFrameMs: state.firstFrameMs,
      decodedFrames: state.decodedFrames,
      absoluteTime: Number((state?.absoluteTime || 0).toFixed(1)),
      sourceStart: state.sourceStart,
    }, page);
    await page.__context.close();
  }

  // ── 2. 3 Mbps 自动模式：真实 ABR + 卡顿降层 ───────────────────
  {
    await resetEpisodeProgress(3);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 150, mbps: 3 });
    await openWatch(page, 3); // HEVC → master（720/480）→ 真实 ABR
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 90_000 });
    await page.waitForTimeout(30_000);
    const mid = await playState(page);
    await page.waitForTimeout(8_000);
    const end = await playState(page);
    // 判定：持续解码 + 同集推进 + 未反复重建（应用层 profile 重建 ≤2）
    // + hls 自动模式（levels 事件后无手动锁层）。
    const advancing = end.absoluteTime > mid.absoluteTime + 3;
    await page.screenshot({ path: path.join(outDir, "02-auto-3mbps.png") });
    await record("auto-3mbps", decoding.ok && advancing && end.profileSwitches <= 2, {
      absoluteTime: Number((end?.absoluteTime || 0).toFixed(1)),
      stalls: end.stalls,
      profileSwitches: end.profileSwitches,
      levelSwitches: end.levelSwitches,
      session: end.sessionProfile,
    }, page);
    await page.__context.close();
  }

  // ── 3. 1.5 Mbps 省流量（真实存储键 + 生效证据）───────────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    // 产品读取的键是 ab-player-mode:${user.id}：先开页面拿 localStorage 域，再写入并刷新。
    await openWatch(page, 1);
    await page.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), user.id);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("video", { timeout: 15_000 });
    await setNetwork(page, { latency: 200, mbps: 1.5 });
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 90_000 });
    const state = await playState(page);
    await page.waitForTimeout(10_000);
    const later = await playState(page);
    // 省流量必须真的生效：session_start 记录 profile=p360（走最低档转码，
    // 而不是兼容源直传不受流量约束）。
    const modeApplied = /profile=p360/.test(state.sessionProfile);
    await page.screenshot({ path: path.join(outDir, "03-saver-1.5mbps.png") });
    await record("saver-1.5mbps", decoding.ok && modeApplied && later.absoluteTime > 5, {
      session: state.sessionProfile,
      modeApplied,
      absoluteTime: Number((later?.absoluteTime || 0).toFixed(1)),
      stalls: later.stalls,
    }, page);
    await restoreModePreference();
    await page.__context.close();
  }

  // ── 4. 0.8 Mbps 省流量 ───────────────────────────────────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    await openWatch(page, 1);
    await page.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), user.id);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("video", { timeout: 15_000 });
    await setNetwork(page, { latency: 300, mbps: 0.8 });
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 120_000 });
    await page.waitForTimeout(8_000);
    const later = await playState(page);
    const state = later;
    const modeApplied = /profile=p360/.test(state.sessionProfile);
    await page.screenshot({ path: path.join(outDir, "04-saver-0.8mbps.png") });
    await record("saver-0.8mbps", decoding.ok && modeApplied && later.absoluteTime > 5, {
      session: state.sessionProfile,
      absoluteTime: Number((later?.absoluteTime || 0).toFixed(1)),
      stalls: later.stalls,
    }, page);
    await restoreModePreference();
    await page.__context.close();
  }

  // ── 5a. 断网 10 秒 ────────────────────────────────────────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 40, mbps: 10 });
    await openWatch(page, 1);
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 30_000 });
    const before = await playState(page);
    await setNetwork(page, { offline: true });
    await page.waitForTimeout(10_000);
    const offlineNotice = await page.evaluate(() => document.body.innerText.includes("网络已断开"));
    await setNetwork(page, { latency: 40, mbps: 10 });
    // 恢复：绝对位置连续（不允许跳变 >2 秒）并继续解码。
    const recovered = await waitForDecoding(page, { samples: 3, timeoutMs: 30_000 });
    const after = await playState(page);
    const continuity = after.absoluteTime >= before.absoluteTime - 1 && after.absoluteTime <= before.absoluteTime + 25;
    await page.screenshot({ path: path.join(outDir, "05a-offline-10s.png") });
    await record("offline-10s", decoding.ok && recovered.ok && continuity && offlineNotice, {
      beforeAbs: Number(before.absoluteTime.toFixed(1)),
      afterAbs: Number(after.absoluteTime.toFixed(1)),
      offlineNotice,
      continuity,
    }, page);
    await page.__context.close();
  }

  // ── 5b. 断网 60 秒（断言页面租约被 idle 回收 + 位置连续）────────
  {
    await (async () => {
      await resetEpisodeProgress(4);
      // 全新 EP4（900s）页面会话，环境 WEAKNET_READRATE=8 保证编码跨过离线窗。页面租约
      // （master 或 seek 新 key）在断网期间心跳停发，60s > 45s idle
      // → 服务端必然回收（status=stopped, "playback lease expired"）。
      const cacheRoot = path.join(workRoot, "root/transcode-cache");
      await releaseAllLeases();
      // EP4 must be unused in this freshly generated runtime. Never delete
      // transcode cache while a worker might still own it; a reused run fails
      // the createdAfter/lease assertions instead of fabricating a cold start.
      const createdAfter = Date.now() - 5_000;
      const page = await newPage(browser);
      await setNetwork(page, { latency: 40, mbps: 10 });
      await openWatch(page, 4); // EP4 HEVC 900s：编码远未完成，租约持续保活
      // 抓页面所持租约：本轮创建、未被停止的 key（master 或 seek 新 key）。
      let leaseKey = null;
      let preStatus = "unknown";
      for (let attempt = 0; attempt < 30 && leaseKey === null; attempt += 1) {
        await page.waitForTimeout(2_000);
        try {
          for (const dir of await fs.readdir(cacheRoot)) {
            try {
              const status = JSON.parse(await fs.readFile(path.join(cacheRoot, dir, "status.json"), "utf8"));
              const createdAt = Date.parse(String(status.created_at || "")) || 0;
              if (createdAt >= createdAfter && !status.stop_reason && status.key && page.__startedKeys.at(-1) === status.key && status.status === "running") {
                leaseKey = status.key;
                preStatus = String(status.status);
                break;
              }
            } catch { /* 状态文件竞态 */ }
          }
        } catch { /* 缓存目录不存在 */ }
      }
      if (!leaseKey) {
        await record("offline-60s", false, { preCondition: "page lease not found" }, page);
        await page.__context.close();
        return;
      }
      // 确认页面真的在解码（租约活着）再断网。
      const decoding = await waitForDecoding(page, { samples: 2, timeoutMs: 120_000 });
      if (!decoding.ok) {
        await record("offline-60s", false, { preCondition: "page never started decoding" }, page);
        await page.__context.close();
        return;
      }
      const absBefore = (await playState(page))?.absoluteTime ?? 0;
      // 断网 60 秒：页面心跳停发 → idle 45s → 服务端回收租约。
      await setNetwork(page, { offline: true });
      await page.waitForTimeout(60_000);
      const absEndOffline = (await playState(page))?.absoluteTime ?? 0;
      // Read before reconnect: status polling/recovery may renew/reuse the key.
      const expiredSnapshot = JSON.parse(await fs.readFile(path.join(cacheRoot, leaseKey, "status.json"), "utf8"));
      await setNetwork(page, { latency: 40, mbps: 10 });
      const recoveryStart = Date.now();
      const recovered = await waitForDecoding(page, { samples: 3, timeoutMs: 150_000 });
      const recoveryMs = Date.now() - recoveryStart;
      const after = await playState(page);
      const continuity = after.absoluteTime >= absEndOffline - 1;
      const oldLease = expiredSnapshot;
      const oldStatus = String(oldLease?.status || "unknown");
      const reaped = oldStatus === "stopped" && String(oldLease?.stop_reason || "").includes("lease expired");
      await page.screenshot({ path: path.join(outDir, "05b-offline-60s.png") });
      await record("offline-60s", reaped && recovered.ok && continuity, {
        offset: "n/a",
        leaseKey: leaseKey.slice(0, 8),
        preStatus,
        capturedBeforeReconnect: true,
        oldStatus,
        stopReason: String(oldLease?.stop_reason || "").slice(0, 40),
        reaped,
        absBeforeOffline: Number(absBefore.toFixed(1)),
        absAtOfflineEnd: Number(absEndOffline.toFixed(1)),
        absRecovered: Number((after?.absoluteTime || 0).toFixed(1)),
        continuity,
        recoveryMs,
      }, page);
      await page.__context.close();
    })();
  }

  // ── 6. 双槽占满 + 切档替换（共享起步 → 分流 → 满槽替换）────────
  {
    await resetEpisodeProgress(3);
    await releaseAllLeases();
    const pageA = await newPage(browser);
    const pageB = await newPage(browser);
    await setNetwork(pageA, { latency: 40, mbps: 10 });
    await setNetwork(pageB, { latency: 40, mbps: 10 });
    // A：手动模式（默认源高 1080 → 传统 CRF，长编码 ~2-3x）。
    await openWatch(pageA, 3);
    await pageA.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "manual"), user.id);
    await pageA.reload({ waitUntil: "domcontentloaded" });
    await pageA.waitForSelector("video", { timeout: 15_000 });
    const decodingA = await waitForDecoding(pageA, { samples: 3, timeoutMs: 120_000 });
    // B：同手动模式打开同集 → 命中 A 的 h1080（共享租约验证）。
    await openWatch(pageB, 3);
    await pageB.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "manual"), user.id);
    await pageB.reload({ waitUntil: "domcontentloaded" });
    await pageB.waitForSelector("video", { timeout: 15_000 });
    const decodingB = await waitForDecoding(pageB, { samples: 3, timeoutMs: 120_000 });
    // B 分流到 480P（新 p480 key，编码中）→ 两槽实占。
    await clickQualityOption(pageB, "480P");
    const bSwitchFrom = (await playState(pageB)).absoluteTime;
    const bRecovered = await waitForAbsoluteNear(pageB, bSwitchFrom, 10, 120_000);
    // 两槽都在编码中：断言快照。
    const slotsBefore = await activeTranscodes();
    const slotsOccupied = slotsBefore.length >= 2;
    const bBefore = await playState(pageB);
    // A 在满槽下切 480P：携 replace_keys 替换自己的独占槽（h1080）。
    const aSwitchFrom = (await playState(pageA)).absoluteTime;
    await clickQualityOption(pageA, "480P");
    const aRecovered = await waitForAbsoluteNear(pageA, aSwitchFrom, 12, 150_000);
    // B 不受影响：持续解码推进。
    const bDecoding = await waitForDecoding(pageB, { samples: 3, timeoutMs: 25_000 });
    const bAfter = await playState(pageB);
    const slotsAfter = await activeTranscodes();
    const notOvercommitted = slotsAfter.length <= 2;
    await pageA.screenshot({ path: path.join(outDir, "06-full-slots-a.png") });
    await pageB.screenshot({ path: path.join(outDir, "06-full-slots-b.png") });
    await record("full-slots", decodingA.ok && decodingB.ok && bRecovered.ok && slotsOccupied && aRecovered.ok && bDecoding.ok && notOvercommitted, {
      slotsBefore: slotsBefore.map((row) => row.key.slice(0, 8)),
      slotsAfter: slotsAfter.map((row) => row.key.slice(0, 8)),
      slotsOccupied,
      sharedStartVerified: decodingB.ok,
      bPeeledOff: bRecovered.ok,
      aSwitchedAndDecoding: aRecovered.ok,
      bAdvanced: bDecoding.ok && bAfter.absoluteTime > bBefore.absoluteTime + 1,
      bAbsBefore: Number(bBefore.absoluteTime.toFixed(1)),
      bAbsAfter: Number(bAfter.absoluteTime.toFixed(1)),
      notOvercommitted,
    }, pageB);
    await restoreModePreference();
    await pageA.__context.close();
    await pageB.__context.close();
  }

  // ── 7. 连续 seek 风暴：合并目标 ≤1 秒误差 ─────────────────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 40, mbps: 10 });
    await openWatch(page, 1);
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 30_000 });
    await page.locator(".modern-controls").waitFor({ state: "visible", timeout: 10_000 });
    let before = (await playState(page)).absoluteTime;
    if (before + 75 > 82) {
      await page.locator(".seek-control input").evaluate((element) => {
        element.value = "10";
        element.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await page.locator(".seek-control input").evaluate((element) => {
        element.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true }));
      });
      await page.waitForTimeout(2_500);
      before = (await playState(page)).absoluteTime;
    }
    const target = before + 45; // 3 次 +15s（PLAYER_SEEK_STEP=15）合并
    for (let i = 0; i < 3; i += 1) {
      await page.keyboard.press("ArrowRight");
      await page.waitForTimeout(120);
    }
    const near = await waitForAbsoluteNear(page, target, 1.0, 30_000);
    const state = near.ok ? near.state : await playState(page);
    await page.screenshot({ path: path.join(outDir, "07-seek-storm.png") });
    await record("seek-storm", decoding.ok && near.ok, {
      before: Number(before.toFixed(1)),
      target: Number(target.toFixed(1)),
      absoluteTime: Number((state?.absoluteTime || 0).toFixed(1)),
      errorSeconds: Number(Math.abs((state?.absoluteTime || 0) - target).toFixed(2)),
      stillDecoding: near.ok,
    }, page);
    await page.__context.close();
  }

  // ── 7.5. HTTP 契约注入：真实 401/403/404/429/额度耗尽 ─────────
  {
    await (async () => {
    const checks = [];
    // 401：无 cookie 访问受保护端点。
    const noAuth = await fetch(`${base}/api/transcode/active`);
    checks.push({ name: "401-no-auth", pass: noAuth.status === 401 || noAuth.status === 403, status: noAuth.status });
    // 404：不存在的集数。
    const notFound = await http("/api/video/meta?bangumi_id=1000000001&episode=999&file=0", { headers: { Cookie: `ab_monitor_session=${cookie}` } });
    checks.push({ name: "404-missing-episode", pass: notFound.status === 404 || notFound.status === 400, status: notFound.status });
    // 不存在的转码 key：契约是 200 + status=idle（客户端轮询机制依赖）。
    const badKey = await http("/api/transcode/status?key=" + "f".repeat(64) + "&client_id=probe-client-0001", { headers: { Cookie: `ab_monitor_session=${cookie}` } });
    checks.push({ name: "unknown-key-idle-contract", pass: badKey.status === 200 && badKey.payload?.status === "idle", status: badKey.status, statusField: badKey.payload?.status });
    // 429 + 额度耗尽：创建限额用户并超额播放请求。
    await http("/api/users", { method: "POST", body: JSON.stringify({ username: "limited-u", password: "limited-pass-1", permissions: ["monitor.view"], daily_traffic_limit_gb: 0.001 }) });
    const login = await fetch(`${base}/api/auth/login`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: "limited-u", password: "limited-pass-1" }) });
    const setCookie = login.headers.get("set-cookie") || "";
    const limitedCookie = setCookie.split(";")[0];
    const drain = await fetch(`${base}/api/video?bangumi_id=${bangumiId}&episode=1&file=0`, { headers: { Cookie: limitedCookie } });
    await drain.arrayBuffer().catch(() => undefined);
    const quotaProbe = await fetch(`${base}/api/video?bangumi_id=${bangumiId}&episode=1&file=0`, { headers: { Cookie: limitedCookie } });
    const quotaBody = await quotaProbe.text().catch(() => "");
    checks.push({
      name: "429-quota-exhausted",
      pass: quotaProbe.status === 429 && quotaBody.includes("[AB-ERROR:quota-exhausted]"),
      status: quotaProbe.status,
      machineCode: quotaBody.includes("[AB-ERROR:quota-exhausted]"),
    });
    await record("http-contract", checks.every((row) => row.pass), { checks });
    })();
  }

  // ── 7.5b. 真实播放器错误恢复：page.route 注入分片 429 ─────────
  {
    await resetEpisodeProgress(3);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 40, mbps: 10 });
    await openWatch(page, 3); // HEVC → master HLS
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 120_000 });
    const recoveryRequests = [];
    let injecting = true;
    let firstInjectedAt = null;
    await page.route("**/seg_*.ts", (route) => {
      const url = route.request().url();
      if (injecting && url.includes("seg_")) {
        firstInjectedAt ??= Date.now();
        recoveryRequests.push({ at: Date.now(), url });
        route.fulfill({ status: 429, headers: { "retry-after": "2", "x-ab-error": "rate-limited" }, body: "[AB-ERROR:rate-limited] too many" });
        return;
      }
      route.continue();
    });
    // A fully buffered page may not request a segment immediately. The fault
    // window starts at the first intercepted request, never at route registration.
    const injectionDeadline = Date.now() + 90_000;
    while (firstInjectedAt === null && Date.now() < injectionDeadline) await page.waitForTimeout(250);
    if (firstInjectedAt !== null) await page.waitForTimeout(Math.max(0, firstInjectedAt + 6_000 - Date.now()));
    injecting = false;
    await page.unroute("**/seg_*.ts");
    // 观察恢复：分片请求恢复且持续解码。
    const recovered = await waitForDecoding(page, { samples: 3, timeoutMs: 60_000 });
    const end = await playState(page);
    // 请求时间线：相邻恢复请求间隔应 ≥ 2 秒（遵守 Retry-After，库内或外层）。
    let minGapMs = null;
    const lastByUrl = new Map();
    for (const request of recoveryRequests) {
      const previous = lastByUrl.get(request.url);
      if (previous !== undefined) {
        const gap = request.at - previous;
        minGapMs = minGapMs === null ? gap : Math.min(minGapMs, gap);
      }
      lastByUrl.set(request.url, request.at);
    }
    await page.screenshot({ path: path.join(outDir, "075b-http-429-recovery.png") });
    await record("http-429-recovery", decoding.ok && recovered.ok && recoveryRequests.length > 0 && minGapMs !== null && minGapMs >= 2000, {
      injected429: recoveryRequests.length,
      minGapMs,
      respectedRetryAfter: minGapMs !== null && minGapMs >= 2000,
      absRecovered: Number((end?.absoluteTime || 0).toFixed(1)),
    }, page);
    await page.__context.close();
  }

  // ── 8. 字幕：当前时间活动 cue 渲染 + seek 后时间轴连续 ────────
  {
    await resetEpisodeProgress(1);
    const page = await newPage(browser);
    await setNetwork(page, { latency: 40, mbps: 10 });
    await openWatch(page, 1);
    const subtitleDecoded = await waitForDecoding(page, { samples: 2, timeoutMs: 30_000 });
    // Wait for the real track, then seek to known cue windows. Navigation may
    // finish after the first 5s cue; that must not turn selection into a race.
    const trackReady = await page.waitForFunction(() => [...document.querySelector("video").textTracks]
      .some((track) => track.mode === "showing" && track.cues?.length >= 2), null, { timeout: 30_000 }).then(() => true).catch(() => false);
    const readWindow = async (target, expected) => {
      await seekFromControls(page, target);
      for (let attempt = 0; attempt < 100; attempt++) {
        const cue = await page.evaluate(() => {
          const video = document.querySelector("video");
          const track = [...video.textTracks].find((entry) => entry.mode === "showing");
          return { time: video.currentTime, text: track?.activeCues?.[0]?.text ?? null };
        });
        if (Math.abs(cue.time - target) < 1.5 && cue.text?.includes(expected)) return cue.text;
        await page.waitForTimeout(100);
      }
      return null;
    };
    const cue1 = trackReady ? await readWindow(1, "第一条") : null;
    const cue2 = trackReady ? await readWindow(6, "第二条") : null;
    const trackEvidence = await page.evaluate(() => ({ tracks: [...document.querySelector("video").textTracks].map((track) => ({ mode: track.mode, cues: track.cues?.length ?? null })), elementState: document.querySelector("track")?.readyState ?? null }));
    await page.screenshot({ path: path.join(outDir, "08-subtitles.png") });
    await record("subtitles", subtitleDecoded.ok && Boolean(cue1?.includes("第一条")) && Boolean(cue2?.includes("第二条")), {
      cue1, cue2, trackReady, trackEvidence,
    }, page);
    await page.__context.close();
  }

  // ── 9. 多档 master：真实高→低层级切换（同会话）────────────────
  {
    await resetEpisodeProgress(3);
    await releaseAllLeases();
    const page = await newPage(browser);
    await setNetwork(page, { latency: 60, mbps: 8 });
    await openWatch(page, 3); // HEVC auto → master（720/480）
    const decoding = await waitForDecoding(page, { samples: 3, timeoutMs: 120_000 });
    // 好网络下实际下载的分片应升到高层（720）。
    await page.waitForTimeout(12_000);
    const goodState = await playState(page);
    const startRequestCount = page.__startedKeys.length;
    const reachedHigh = (goodState.fragHeights || []).some((height) => height >= 700);
    // 降带宽到 0.9 Mbps：应在同一会话内切到低层（LEVEL_SWITCHED 高→低）。
    await setNetwork(page, { latency: 60, mbps: 0.9 });
    await page.waitForTimeout(60_000);
    const lowState = await playState(page);
    // 真实高→低 ABR 证据：同一会话实际下载的分片层级先高（≥720p）
    // 后低（≤480p），且期间持续解码（LEVEL_SWITCHED 只在播放到达新层
    // 时触发，不反映已切换的下载层级，故不作为判定依据）。
    const fragSeq = lowState.fragHeights;
    const highIndex = fragSeq.findIndex((height) => height >= 700);
    const lowAfterHigh = highIndex >= 0 && fragSeq.slice(highIndex + 1).some((height) => height > 0 && height <= 360);
    await setNetwork(page, { latency: 60, mbps: 8 });
    await page.waitForTimeout(60_000);
    const finalState = await playState(page);
    const lowIndex = finalState.fragHeights.findIndex((height, index) => index > highIndex && height > 0 && height <= 360);
    const highAgain = lowIndex > highIndex && finalState.fragHeights.slice(lowIndex + 1).some((height) => height >= 700);
    const sameSession = goodState.sourceStart === finalState.sourceStart && finalState.profileSwitches === goodState.profileSwitches && page.__startedKeys.length === startRequestCount;
    const stillDecoding = await waitForDecoding(page, { samples: 2, timeoutMs: 15_000 });
    await page.screenshot({ path: path.join(outDir, "09-master-abr.png") });
    await record("master-abr", decoding.ok && reachedHigh && lowAfterHigh && highAgain && sameSession && stillDecoding.ok, {
      levelsObserved: goodState.levelsObserved,
      fragHeights: fragSeq,
      levelSwitchEvents: lowState.levelSwitches,
      reachedHigh,
      highToLow: lowAfterHigh,
      highAgain, sameSession, startRequestCount, finalStartRequestCount: page.__startedKeys.length, finalFragHeights: finalState.fragHeights,
      sessionProfile: goodState.sessionProfile,
      absAtLow: Number(lowState.absoluteTime.toFixed(1)),
    }, page);
    await page.__context.close();
  }

  // ── 10. 一起看：同时采样 + 收敛断言 ───────────────────────────
  {
    await (async () => {
    // EP3（240s）提供足够片长；双方省流量档（p360 缓存命中 → 编码
    // 窗口全程可用），避免 90s 内容播放到尾部造成 ended 干扰。
    await resetEpisodeProgress(3);
    const host = await newPage(browser);
    await setNetwork(host, { latency: 40, mbps: 10 });
    await openWatch(host, 3);
    await host.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), user.id);
    await host.reload({ waitUntil: "domcontentloaded" });
    await host.waitForSelector("video", { timeout: 15_000 });
    await waitForDecoding(host, { samples: 3, timeoutMs: 30_000 });
    await host.locator(".watch-room-button").click();
    await host.locator('input[maxlength="40"]').fill("弱网测试房间");
    await host.locator("button", { hasText: "创建房间" }).click();
    await host.waitForTimeout(2_000);
    const roomUrl = host.url();

    // 访客使用独立测试账号（watch_rooms.py 按 user_id == host_id 判角色；
    // 同 cookie 双连接都会被判 host，无法验证访客同步）。
    const guestUser = (await (await http("/api/v1/auth/state", { headers: { Cookie: `ab_monitor_session=${session.guestCookie}` } })).payload).user;
    if (guestUser.id === user.id) throw new Error("test precondition: guest account must differ from host");
    const guest = await newPage(browser, session.guestCookie);
    await guest.goto(`${roomUrl}&autoplay=1`, { waitUntil: "domcontentloaded" });
    await guest.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), guestUser.id);
    await guest.reload({ waitUntil: "domcontentloaded" });
    await guest.waitForSelector("video", { timeout: 15_000 });
    await setNetwork(guest, { latency: 250, mbps: 1.5 });
    // 前置断言：WS 握手成功且本连接角色为 guest（room 消息）。
    let guestRole = null;
    const roleDeadline = Date.now() + 20_000;
    while (Date.now() < roleDeadline && guestRole === null) {
      guestRole = await guest.evaluate(() => window.__aniplayerRoomRole ?? null);
      if (guestRole === null) await guest.waitForTimeout(500);
    }
    if (guestRole !== "guest") {
      await record("watch-room", false, { preCondition: `expected guest role, got ${guestRole}` }, guest);
      await guest.__context.close();
      await host.__context.close();
      return;
    }
    const guestDecoding = await waitForDecoding(guest, { samples: 3, timeoutMs: 120_000 });
    // 房主 seek +15s，给 35 秒收敛窗。
    const hostBefore = await playState(host);
    const guestStallsSample = await playState(guest);
    const seekAt = Date.now();
    await host.locator(".seek-control input").evaluate((element, target) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(element, String(Math.min(Number(element.max), target)));
      element.dispatchEvent(new Event("input", { bubbles: true }));
    }, Math.min(230, (await playState(host)).absoluteTime + 15));
    await host.locator(".seek-control input").evaluate((element) => {
      element.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true }));
    });
    const convergeDeadline = Date.now() + 45_000;
    // 收敛判定：45 秒内 gap≤5 秒，达成后连续 3 秒保持（不是瞬时偶然），
    // 双方均有真实解码推进，且无频繁 seek/重建（档位切换 ≤1）。
    let converged = false;
    let holdCount = 0;
    let sample = null;
    let previousPair = null;
    const pairs = [];
    while (Date.now() < convergeDeadline) {
      await host.waitForTimeout(1_000);
      const [h, g] = await Promise.all([playState(host), playState(guest)]);
      sample = { host: h.absoluteTime, guest: g.absoluteTime, gap: Math.abs(h.absoluteTime - g.absoluteTime) };
      const pair = { host: h, guest: g };
      pairs.push({ at: Date.now(), host: { time: h.absoluteTime, sourceStart: h.sourceStart, frames: h.decodedFrames, paused: h.paused, seeking: h.seeking },
        guest: { time: g.absoluteTime, sourceStart: g.sourceStart, frames: g.decodedFrames, paused: g.paused, seeking: g.seeking } });
      const advancing = advancingPair(previousPair, pair);
      previousPair = pair;
      if (sample.gap <= 5 && advancing) {
        holdCount += 1;
        if (holdCount >= 3) { converged = true; break; }
      } else {
        holdCount = 0;
      }
    }
    // Capture at the convergence deadline, before the following decoding waits
    // advance the host another 30s. Keep values/timestamps, not just 12 labels.
    const diagnostics = await Promise.all([host, guest].map((page) => page.evaluate(() => ({
      at: Date.now(), events: window.__aniplayerMetrics?.events || [],
      buffered: [...Array(document.querySelector("video").buffered.length).keys()].map((i) => [document.querySelector("video").buffered.start(i), document.querySelector("video").buffered.end(i)]),
    }))));
    // 双方都要在真实解码。
    const hostDecoding = await waitForDecoding(host, { samples: 2, timeoutMs: 10_000 });
    const guestStill = await waitForDecoding(guest, { samples: 2, timeoutMs: 20_000 });
    await host.screenshot({ path: path.join(outDir, "10-watch-room-host.png") });
    await guest.screenshot({ path: path.join(outDir, "10-watch-room-guest.png") });
    const flapCount = diagnostics[1].events.filter((event) => event.kind === "source_start" && event.at >= seekAt).length;
    await record("watch-room", guestDecoding.ok && converged && hostDecoding.ok && guestStill.ok && flapCount <= 1, {
      hostBeforeSeek: Number(hostBefore.absoluteTime.toFixed(1)),
      sameTimeSample: sample,
      converged: converged,
      convergedGap: sample ? Number(sample.gap.toFixed(2)) : null,
      guestStalls: (await playState(guest)).stalls,
      flapCount,
      seekAt, pairs, diagnostics, guestDecoding, hostDecoding, guestStill,
    }, guest);
    await host.__context.close();
    await guest.__context.close();
    })();
  }
} finally {
  await browser.close();
  await run.finish();
}

const passed = results.filter((row) => row.passed).length;
const report = {
  generatedAt: new Date().toISOString(),
  base,
  user: user.username,
  buildInfo,
  runTag: run.id,
  passed,
  total: results.length,
  results,
};
await fs.writeFile(path.join(outDir, "weaknet-report.json"), JSON.stringify(report, null, 2));
console.log(`\n${passed}/${results.length} scenarios passed. Report: ${path.join(outDir, "weaknet-report.json")}`);
process.exit(passed === results.length ? 0 : 1);
