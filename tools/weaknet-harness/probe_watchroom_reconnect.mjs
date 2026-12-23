import { advancingPair } from "./uiActions.mjs";
// 一起看访客断线重连子场景（审查六）。
//
// 前置：房主建房播放（EP3 240s，双方 data-saver 档）；访客（独立账号）
// 加入并收敛（gap≤5 保持 3s）。
// 场景：
//   1. 房主 seek +15s（拉开差距，双方再收敛）。
//   2. 访客断网 8s（CDP offline）：房主继续播放，差距拉大到 ≥8s。
//   3. 访客恢复联网：WS 指数退避重连 → room 消息带房主 state →
//      synchronizeGuest(force) → 访客追平房主。
// 断言：重连后 30s 内 gap≤5 保持 3s，访客在房主新位置附近解码推进
// （跟随房主，而不是从断网前的旧位置继续）。

import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { beginRun } from "./runContext.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const run = await beginRun("probe_watchroom_reconnect");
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

async function newPage(browser, cookieOverride = null) {
  const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: cookieOverride || cookie, url: base }]);
  const page = await context.newPage();
  page.__context = context;
  page.__cdp = await context.newCDPSession(page);
  await page.__cdp.send("Network.enable");
  return page;
}

async function playState(page) {
  return page.evaluate(() => {
    const video = document.querySelector("video");
    const metrics = window.__aniplayerMetrics;
    const events = metrics?.events || [];
    const sourceStart = events.filter((event) => event.kind === "source_start").at(-1)?.value ?? 0;
    const quality = video?.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null;
    return {
      absoluteTime: sourceStart + (video?.currentTime || 0),
      decodedFrames: quality ? quality.totalVideoFrames : 0,
      paused: video?.paused ?? true,
      seeking: video?.seeking ?? false,
    };
  });
}

async function waitForDecoding(page, { samples = 2, timeoutMs = 30_000 } = {}) {
  const deadline = Date.now() + timeoutMs;
  let last = -1;
  let count = 0;
  while (Date.now() < deadline) {
    const state = await playState(page);
    if (state.decodedFrames > last && state.decodedFrames > 0 && !state.paused) {
      count += 1;
      if (count >= samples) return { ok: true, decoded: state.decodedFrames };
    } else {
      count = 0;
    }
    last = state.decodedFrames;
    await sleep(700);
  }
  return { ok: false, decoded: last };
}

const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
    || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  headless: true,
});
let host = null;
let guest = null;
try {
  await resetProgress(3);

  // ── 房主建房 ──
  host = await newPage(browser);
  await host.__cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 40, downloadThroughput: Mbps(8), uploadThroughput: Mbps(8),
  });
  await host.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=3&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await host.waitForSelector("video", { timeout: 15_000 });
  const user = (await (await http("/api/v1/auth/state")).payload).user;
  await host.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), user.id);
  await host.reload({ waitUntil: "domcontentloaded" });
  await host.waitForSelector("video", { timeout: 15_000 });
  await waitForDecoding(host, { samples: 3, timeoutMs: 60_000 });
  await host.locator(".watch-room-button").click();
  await host.locator('input[maxlength="40"]').fill("断线重连测试房间");
  await host.locator("button", { hasText: "创建房间" }).click();
  await host.waitForTimeout(2_000);
  const roomUrl = host.url();

  // ── 访客加入 ──
  const guestUser = (await (await http("/api/v1/auth/state", { headers: { Cookie: `ab_monitor_session=${session.guestCookie}` } })).payload).user;
  if (guestUser.id === user.id) throw new Error("test precondition: guest account must differ from host");
  guest = await newPage(browser, session.guestCookie);
  await guest.goto(`${roomUrl}&autoplay=1`, { waitUntil: "domcontentloaded" });
  await guest.evaluate((userId) => localStorage.setItem(`ab-player-mode:${userId}`, "data-saver"), guestUser.id);
  await guest.reload({ waitUntil: "domcontentloaded" });
  await guest.waitForSelector("video", { timeout: 15_000 });
  await guest.__cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 200,
    downloadThroughput: Mbps(2), uploadThroughput: Mbps(2),
  });
  let guestRole = null;
  const roleDeadline = Date.now() + 20_000;
  while (Date.now() < roleDeadline && guestRole === null) {
    guestRole = await guest.evaluate(() => window.__aniplayerRoomRole ?? null);
    if (guestRole === null) await guest.waitForTimeout(500);
  }
  check("R0: 访客以 guest 角色加入", guestRole === "guest", { guestRole });
  const guestJoined = await waitForDecoding(guest, { samples: 3, timeoutMs: 120_000 });
  check("R1: 访客起播解码", guestJoined.ok, { decoded: guestJoined.decoded });

  // 初始收敛（gap≤5 保持 3s）。
  const converge = async (timeoutMs, label) => {
    const deadline = Date.now() + timeoutMs;
    let hold = 0;
    let lastSample = null;
    let previousPair = null;
    while (Date.now() < deadline) {
      const [h, g] = await Promise.all([playState(host), playState(guest)]);
      lastSample = { host: Number(h.absoluteTime.toFixed(1)), guest: Number(g.absoluteTime.toFixed(1)), gap: Number(Math.abs(h.absoluteTime - g.absoluteTime).toFixed(2)) };
      const pair = { host: h, guest: g };
      const advancing = advancingPair(previousPair, pair);
      previousPair = pair;
      if (Math.abs(h.absoluteTime - g.absoluteTime) <= 5 && advancing) {
        hold += 1;
        if (hold >= 3) return { ok: true, sample: lastSample };
      } else {
        hold = 0;
      }
      await sleep(1_000);
    }
    return { ok: false, sample: lastSample };
  };

  // ── 阶段 1：房主 seek +15s，双方收敛 ──
  const beforeSeek = await playState(host);
  await host.locator(".seek-control input").evaluate((element, target) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(element, String(Math.min(Number(element.max), target)));
    element.dispatchEvent(new Event("input", { bubbles: true }));
  }, Math.min(230, beforeSeek.absoluteTime + 15));
  await host.locator(".seek-control input").evaluate((element) => {
    element.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true }));
  });
  const phase1 = await converge(45_000, "seek 后");
  check("R2: 房主 seek 后双方收敛", phase1.ok, phase1.sample);

  // ── 阶段 2：访客断网 8s，房主继续播放 ──
  const guestBeforeDrop = await playState(guest);
  await guest.__cdp.send("Network.emulateNetworkConditions", {
    offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0,
  });
  await sleep(8_000);
  const hostAfterDrop = await playState(host);
  const gapAfterDrop = Math.abs(hostAfterDrop.absoluteTime - guestBeforeDrop.absoluteTime);
  check("R3: 断网期间差距拉大（≥7s，8s 断窗扣采样抖动）", gapAfterDrop >= 7, {
    gapAfterDrop: Number(gapAfterDrop.toFixed(1)),
    guestAt: Number(guestBeforeDrop.absoluteTime.toFixed(1)),
    hostAt: Number(hostAfterDrop.absoluteTime.toFixed(1)),
  });

  // ── 阶段 3：恢复联网 → WS 重连 → 访客追平房主 ──
  await guest.__cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: 200,
    downloadThroughput: Mbps(2), uploadThroughput: Mbps(2),
  });
  // 访客按房主当前位置解码（跟随，而不是从旧位置继续）。
  const reconnected = await converge(30_000, "重连后");
  const guestAfter = await playState(guest);
  // 跟随判定：访客已越过"断网瞬间房主的位置"，且从断网位置大幅前进
  // （≥断网时差距-2s；房主此后仍在播放，实时收敛见 R4）。
  const followedHost = guestAfter.absoluteTime >= hostAfterDrop.absoluteTime
    && guestAfter.absoluteTime >= guestBeforeDrop.absoluteTime + gapAfterDrop - 2;
  check("R4: 重连后访客追平房主（gap≤5 保持 3s）", reconnected.ok, reconnected.sample);
  check("R5: 访客跟随房主新位置（而非断网前旧位置）", followedHost, {
    hostAtDrop: Number(hostAfterDrop.absoluteTime.toFixed(1)),
    guestAtDrop: Number(guestBeforeDrop.absoluteTime.toFixed(1)),
    guestResumedAt: Number(guestAfter.absoluteTime.toFixed(1)),
  });
  const guestStillDecoding = await waitForDecoding(guest, { samples: 2, timeoutMs: 20_000 });
  check("R6: 重连后访客持续解码", guestStillDecoding.ok, { decoded: guestStillDecoding.decoded });

  await host.screenshot({ path: path.join(outDir, "reconnect-host.png") });
  await guest.screenshot({ path: path.join(outDir, "reconnect-guest.png") });
} finally {
  await host?.__context.close().catch(() => undefined);
  await guest?.__context.close().catch(() => undefined);
  await browser.close().catch(() => undefined);
  // 清房：关闭房主残留房间。
  try {
    const { payload } = await http("/api/v1/watch-rooms");
    for (const room of payload?.rooms || []) {
      await http(`/api/v1/watch-rooms/${encodeURIComponent(room.id)}`, { method: "DELETE" });
    }
  } catch { /* 尽力清理 */ }
}

const failed = results.filter((row) => !row.passed);
await fs.writeFile(path.join(outDir, "probe-results.json"), JSON.stringify({ results, failed: failed.length }, null, 2));
console.log(`\n${results.length - failed.length}/${results.length} checks passed — artifacts: ${outDir}`);
await run.finish();
process.exit(failed.length > 0 ? 1 : 0);
