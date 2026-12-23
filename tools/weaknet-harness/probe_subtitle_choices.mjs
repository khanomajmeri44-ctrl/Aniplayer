import { resetProgress as resetSyntheticProgress } from "./resetProgress.mjs";
import { isSubtitleCatalog } from "./requestMatchers.mjs";
// 第六轮：保留 R5 原件，修正控件与取证的字幕/引擎探针（独立新文件，正式矩阵运行前固定，运行期不得改动）。
//  C0: 浏览器实际动态加载 player-lite（muxed-light 引擎），内容 SHA-256 与当前构建一致；
//      完整引擎 player chunk 不得被请求。记录 hls_runtime / hls_runtime_ready 指标。
//  A:  目录请求从导航起真实挂起（>1.2s 迟到前提成立），用户先通过页面菜单明确"关闭字幕"，
//      再放行目录 → 关闭状态保持；不自动重开、零 VTT 请求、无新 /api/transcode/start。
//  B:  同样真实挂起目录；放行时在服务端真实目录 JSON 上注入一条 render_mode=burn 条目
//      （注入内容全程记录）→ 默认接入的只能是软字幕轨道；烧录条目不得被自动选择，
//      无新 start、video.currentSrc 不变（不换源）。
import { createRequire } from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
import { createHash } from "node:crypto";
import { beginRun, repoRoot } from "./runContext.mjs";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const run = await beginRun("subtitle-choices");
const base = run.session.base;
const results = [];
const catalogTrace = [];
const check = (name, passed, evidence) => { results.push({ name, passed, evidence }); console.log(`${passed ? "PASS" : "FAIL"} ${name}`); };
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const waitFrames = async (page, minimum = 20) => {
  for (let i = 0; i < 150; i += 1) {
    const frames = await page.evaluate(() => document.querySelector("video")?.getVideoPlaybackQuality?.().totalVideoFrames ?? 0);
    if (frames > minimum) return frames;
    await sleep(700);
  }
  return 0;
};

let browser;
try {
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required"] });

  const newPage = async () => {
    const context = await browser.newContext({ viewport: { width: 1380, height: 900 } });
    await context.addCookies([{ name: "ab_monitor_session", value: run.session.cookie, url: base }]);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.stack || String(error)));
    const cdp = await context.newCDPSession(page);
    await cdp.send("Network.enable");
    cdp.on("Network.requestWillBeSent", (event) => {
      if (new URL(event.request.url).pathname !== "/api/subtitles") return;
      catalogTrace.push({ requestId: event.requestId, at: Date.now(), episode: new URL(event.request.url).searchParams.get("episode"), initiator: event.initiator });
    });
    return { context, page, errors };
  };
  const watchUrl = (episode) => `${base}/watch?bangumi_id=${run.session.items[0].id}&episode=${episode}&file=0&autoplay=1`;
  const resetProgress = (episode) => resetSyntheticProgress(run.session, episode);
  const trackState = (page) => page.evaluate(() => [...(document.querySelector("video")?.textTracks || [])].map((track) => ({ mode: track.mode, kind: track.kind, cues: track.cues?.length ?? null })));
  const openSubtitleMenu = async (page) => {
    await page.locator("video").scrollIntoViewIfNeeded();
    await page.locator("video").hover();
    const trigger = page.locator('button[aria-label="字幕"]').first();
    // Hover opens this desktop menu; clicking immediately would toggle it closed.
    await trigger.focus();
    if (await trigger.getAttribute("aria-expanded") !== "true") await trigger.press("Enter");
  };
  const closeViaMenu = async (page) => {
    await openSubtitleMenu(page);
    await page.waitForSelector('button:has-text("关闭字幕")', { timeout: 5_000 });
    await page.locator('button:has-text("关闭字幕")').first().click();
  };

  // ── C0: player-lite 动态加载与内容哈希 ──
  try {
    await resetProgress(4);
    const { context, page, errors } = await newPage();
    const starts = [];
    page.on("request", (request) => {
      const pathname = new URL(request.url()).pathname;
      if (pathname === "/api/transcode/start") starts.push(request.postDataJSON() || {});
    });
    await page.goto(watchUrl(4), { waitUntil: "domcontentloaded", timeout: 90_000 });
    const frames = await waitFrames(page);
    const metrics = await page.evaluate(() => ({
      events: (window.__aniplayerMetrics?.events || []).filter((event) => ["hls_runtime", "hls_runtime_ready", "session_start", "direct_skip"].includes(event.kind)),
      playerLite: performance.getEntriesByType("resource").filter((entry) => /player-lite-[^/]*\.js/.test(entry.name)).map((entry) => entry.name),
      playerFull: performance.getEntriesByType("resource").filter((entry) => /\/player-(?!lite-)[^/]*\.js/.test(entry.name)).map((entry) => entry.name),
    }));
    const assetsDir = path.join(repoRoot, "frontend-dist/assets");
    const assets = await fs.readdir(assetsDir);
    const liteAsset = assets.find((name) => /^player-lite-.*\.js$/.test(name));
    const expectedDigest = createHash("sha256").update(await fs.readFile(path.join(assetsDir, liteAsset))).digest("hex");
    const loadedUrl = metrics.playerLite.at(-1);
    const inPageDigest = loadedUrl ? await page.evaluate(async (url) => {
      const digest = await crypto.subtle.digest("SHA-256", await (await fetch(url)).arrayBuffer());
      return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    }, loadedUrl) : null;
    const runtimeEvent = metrics.events.find((event) => event.kind === "hls_runtime");
    check("C0: muxed 转码会话选择 player-lite 引擎（hls_runtime=muxed-light）",
      frames > 0 && runtimeEvent?.detail === "muxed-light" && metrics.playerLite.length > 0,
      { frames, runtimeEvent, ready: metrics.events.find((event) => event.kind === "hls_runtime_ready"), playerLite: metrics.playerLite, sessionStart: metrics.events.find((event) => event.kind === "session_start") });
    check("C0: 浏览器加载的 player-lite 内容 SHA-256 与当前构建一致",
      inPageDigest === expectedDigest,
      { loadedUrl, expectedAsset: liteAsset, expectedDigest, inPageDigest });
    check("C0: 完整引擎 player chunk 未被该会话请求",
      metrics.playerFull.length === 0,
      { playerFull: metrics.playerFull });
    check("C0: 零页面错误", errors.length === 0, { errors });
    await page.screenshot({ path: path.join(run.outDir, "c0-player-lite.png") });
    await context.close();
  } catch (error) {
    check("C0 异常", false, { error: String(error).slice(0, 300) });
  } finally { for (const context of browser.contexts()) await context.close(); }

  // ── A: 真实迟到目录 + 用户菜单明确关闭 → 保持关闭 ──
  try {
    await resetProgress(1);
    const { context, page, errors } = await newPage();
    let releaseCatalog;
    const catalogGate = new Promise((resolve) => { releaseCatalog = resolve; });
    const catalogOpenedAt = Date.now();
    let catalogReleasedAt = null;
    let catalogRequests = 0;
    let catalogReleased = false;
    const startLog = [];
    const vttLog = [];
    page.on("request", (request) => {
      const pathname = new URL(request.url()).pathname;
      if (pathname === "/api/transcode/start") startLog.push({ at: Date.now(), body: request.postDataJSON() || {} });
      if (pathname === "/api/subtitles/vtt") vttLog.push({ at: Date.now(), url: request.url() });
    });
    await page.route(isSubtitleCatalog, async (route) => {
      catalogRequests += 1;
      await catalogGate;
      catalogReleased = true;
      await route.continue().catch(() => undefined);
    });
    await page.goto(watchUrl(1), { waitUntil: "domcontentloaded", timeout: 90_000 });
    const frames = await waitFrames(page);
    const beforeClose = { tracks: await trackState(page), catalogRequests, catalogReleased };
    // 目录自导航起挂起，播放已开始远超 1.2s 迟到窗口。
    await closeViaMenu(page);
    await sleep(600);
    const afterClose = { tracks: await trackState(page) };
    const startsBeforeRelease = startLog.length;
    catalogReleasedAt = Date.now(); releaseCatalog();
    await sleep(3_000);

    const afterRelease = { tracks: await trackState(page), catalogRequests };
    let menuSelectedAfter = null;
    try {
      await openSubtitleMenu(page);
      await page.waitForSelector('button:has-text("关闭字幕")', { timeout: 5_000 });
      menuSelectedAfter = await page.locator('button:has-text("关闭字幕")').first().getAttribute("class");
      await page.keyboard.press("Escape");
    } catch (error) { menuSelectedAfter = `menu-error:${error}`; }
    check("A: 前提成立——目录自导航起挂起，播放开始时仍无字幕且目录未返回",
      frames > 0 && beforeClose.catalogRequests >= 1 && beforeClose.catalogReleased === false && beforeClose.tracks.every((track) => track.mode !== "showing"),
      { frames, ...beforeClose });
    check("A: 用户菜单关闭后目录放行仍保持关闭（不自动重开、零 VTT、无新 start）",
      afterRelease.tracks.every((track) => track.mode !== "showing")
      && vttLog.length === 0
      && startLog.length === startsBeforeRelease
      && String(menuSelectedAfter || "").includes("selected"),
      { afterClose, afterRelease, vttLog, startLog, menuSelectedAfter });
    check("A: 零页面错误", errors.length === 0, { errors });
    await page.screenshot({ path: path.join(run.outDir, "a-user-close.png") });
    await context.close();
  } catch (error) {
    check("A 异常", false, { error: String(error).slice(0, 300) });
  } finally { for (const context of browser.contexts()) await context.close(); }

  // ── B: 真实迟到目录 + 注入烧录条目 → 不自动选择烧录、不换源 ──
  try {
    await resetProgress(2);
    const { context, page, errors } = await newPage();
    let releaseCatalog;
    const catalogGate = new Promise((resolve) => { releaseCatalog = resolve; });
    const catalogOpenedAt = Date.now();
    let catalogReleasedAt = null;
    let catalogRequests = 0;
    const startLog = [];
    const vttLog = [];
    page.on("request", (request) => {
      const pathname = new URL(request.url()).pathname;
      if (pathname === "/api/transcode/start") startLog.push({ at: Date.now(), body: request.postDataJSON() || {} });
      if (pathname === "/api/subtitles/vtt") vttLog.push({ at: Date.now(), url: request.url() });
    });
    let injection = null;
    await page.route(isSubtitleCatalog, async (route) => {
      catalogRequests += 1;
      await catalogGate;
      const response = await route.fetch().catch(() => null);
      if (!response) { await route.continue().catch(() => undefined); return; }
      const original = await response.json().catch(() => ({ subtitles: [] }));
      const burned = {
        id: "r5-probe-injected-burn", name: "R5探针注入·烧录轨", language: "简体", language_code: "zh-cn",
        format: "ass", source: "external", render_mode: "burn", high_fidelity: true,
        embedded_font_count: 0, embedded_fonts_truncated: false, usable: true, related: true, deletable: false, image: false,
      };
      injection = { originalSubtitles: original.subtitles, injected: burned };
      const body = JSON.stringify({ ...original, subtitles: [...(original.subtitles || []), burned] });
      await route.fulfill({ status: response.status(), headers: response.headers(), body }).catch(() => undefined);
    });
    await page.goto(watchUrl(2), { waitUntil: "domcontentloaded", timeout: 90_000 });
    const frames = await waitFrames(page);
    const srcBefore = await page.evaluate(() => document.querySelector("video")?.currentSrc || "");
    const tracksBefore = await trackState(page);
    const startsBefore = startLog.length;
    catalogReleasedAt = Date.now(); releaseCatalog();
    await sleep(3_500);
    const srcAfter = await page.evaluate(() => document.querySelector("video")?.currentSrc || "");
    const tracksAfter = await trackState(page);
    const startsAfter = startLog.length;
    let burnInMenu = null;
    try {
      await openSubtitleMenu(page);
      await page.waitForSelector('button:has-text("R5探针注入·烧录轨")', { timeout: 5_000 });
      burnInMenu = {
        present: true,
        label: (await page.locator('button:has-text("R5探针注入·烧录轨")').first().textContent()) || "",
        selected: String(await page.locator('button:has-text("R5探针注入·烧录轨")').first().getAttribute("class")).includes("selected"),
      };
      await page.keyboard.press("Escape");
    } catch (error) { burnInMenu = { present: false, error: String(error).slice(0, 120) }; }
    check("B: 前提成立——目录挂起至播放开始后才放行（真实迟到 >1.2s）",
      frames > 0 && catalogRequests >= 1 && catalogReleasedAt - catalogOpenedAt > 1_200 && Boolean(injection),
      { frames, catalogRequests, tracksBefore });
    check("B: 注入烧录条目后不换源（无新 start、currentSrc 不变）且烧录未被自动选择",
      srcAfter === srcBefore && startsAfter === startsBefore && burnInMenu.present && !burnInMenu.selected,
      { srcBefore: srcBefore.slice(-60), srcAfter: srcAfter.slice(-60), startsBefore, startsAfter, burnInMenu, vttLog });
    check("B: 注入条目以高保真排版呈现于目录（premise 真实进入前端状态）",
      Boolean(burnInMenu.label && burnInMenu.label.includes("高保真排版")),
      { burnInMenu });
    check("B: 零页面错误", errors.length === 0, { errors });
    check("B: catalog request origins recorded", catalogTrace.length > 0, {
      trace: catalogTrace,
      metrics: await page.evaluate(() => (window.__aniplayerMetrics?.events || []).filter((e) => e.kind === "subtitle_catalog_request")),
    });
    await page.screenshot({ path: path.join(run.outDir, "b-late-burn.png") });
    await fs.writeFile(path.join(run.outDir, "injection.json"), JSON.stringify(injection, null, 2));
    await context.close();
  } catch (error) {
    check("B 异常", false, { error: String(error).slice(0, 300) });
  }
} finally {
  await browser?.close();
  process.exitCode = results.length > 0 && results.every((row) => row.passed) ? 0 : 1;
  await fs.writeFile(path.join(run.outDir, "probe-results.json"), JSON.stringify({ results, catalogTrace, failed: results.filter((row) => !row.passed).length }, null, 2));
  console.log(`\n${results.filter((row) => row.passed).length}/${results.length} checks passed — artifacts: ${run.outDir}`);
  await run.finish();
}
