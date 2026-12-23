import { createRequire } from "node:module";
import fs from "node:fs/promises";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const token = process.env.AB_MONITOR_TEST_SESSION;
if (!token) throw new Error("AB_MONITOR_TEST_SESSION is required");
const base = process.env.ANIPLAYER_E2E_BASE || "http://127.0.0.1:7894";
const output = new URL("../outputs/", import.meta.url);
await fs.mkdir(output, { recursive: true });
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });

async function openPlayer(width, height, bangumiId = 19, episode = 1) {
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=${episode}&file=0`, { waitUntil: "domcontentloaded" });
  await page.locator(".watch-episode-picker").waitFor({ state: "visible", timeout: 30_000 });
  return { context, page, errors };
}

{
  const { context, page, errors } = await openPlayer(1440, 900, 8, 48);
  const autoTrack = page.locator("video track");
  await autoTrack.waitFor({ state: "attached", timeout: 30_000 });
  await page.waitForFunction(() => document.querySelector("video track")?.readyState === 2);
  const autoTrackState = await page.locator("video").evaluate((video) => ({
    count: video.textTracks.length,
    modes: Array.from(video.textTracks).map((track) => track.mode),
  }));
  if (autoTrackState.count !== 1 || autoTrackState.modes[0] !== "showing") {
    throw new Error(`the preferred subtitle was not enabled automatically: ${JSON.stringify(autoTrackState)}`);
  }
  await page.getByRole("button", { name: "字幕", exact: true }).hover();
  const textSubtitle = page.locator('.control-popover[aria-label="字幕"] button').filter({ hasText: ".srt" });
  const subtitleCount = await textSubtitle.count();
  if (subtitleCount !== 1) throw new Error(`expected one text subtitle, found ${subtitleCount}`);
  await textSubtitle.click();
  const trackElement = page.locator("video track");
  await trackElement.waitFor({ state: "attached" });
  await page.waitForFunction(() => document.querySelector("video track")?.readyState === 2);
  const trackState = await page.locator("video").evaluate((video) => ({
    count: video.textTracks.length,
    modes: Array.from(video.textTracks).map((track) => track.mode),
    danmaku: document.querySelector(".danmaku-layer")?.classList.contains("enabled"),
  }));
  if (trackState.count !== 1 || trackState.modes[0] !== "showing" || !trackState.danmaku) {
    throw new Error(`subtitle and danmaku are not active together: ${JSON.stringify(trackState)}`);
  }
  const trackUrl = await trackElement.getAttribute("src");
  const subtitleResponse = await page.request.get(new URL(trackUrl, base).toString());
  const subtitleBody = await subtitleResponse.text();
  if (!subtitleResponse.ok() || !subtitleBody.startsWith("WEBVTT") || !subtitleBody.includes("-->")) {
    throw new Error("the selected text subtitle did not return valid WebVTT cues");
  }
  // 弹幕开关已并入“弹幕设置”菜单（.danmaku-switch），独立的“关闭弹幕”/“开启弹幕”按钮已移除；
  // 切换两次验证开关弹幕不会改变已选字幕轨道。
  await page.getByRole("button", { name: "弹幕设置", exact: true }).hover();
  const danmakuSwitch = page.locator('.control-popover[aria-label="弹幕设置"] .danmaku-switch');
  await danmakuSwitch.click();
  const modeWithoutDanmaku = await page.locator("video").evaluate((video) => video.textTracks[0]?.mode);
  await danmakuSwitch.click();
  const modeWithDanmaku = await page.locator("video").evaluate((video) => video.textTracks[0]?.mode);
  if (modeWithoutDanmaku !== "showing" || modeWithDanmaku !== "showing") {
    throw new Error("toggling danmaku changed the selected subtitle track");
  }
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

if (process.env.AB_MONITOR_SUBTITLE_ONLY === "1") {
  await browser.close();
  console.log("subtitle and danmaku compatibility e2e passed");
  process.exit(0);
}

{
  const { context, page, errors } = await openPlayer(1440, 900);
  const episodeButtons = page.locator(".watch-episode-grid button");
  if (await episodeButtons.count() !== 13) throw new Error("desktop episode picker did not render all episodes");
  if (await page.locator(".watch-episode-grid button.active").count() !== 1) throw new Error("current episode is not uniquely selected");
  await page.locator(".watch-theater").hover();
  await page.locator(".player-episode-title").waitFor({ state: "visible" });
  const volumeLayout = await page.locator(".volume-popover input").evaluate((node) => {
    const style = getComputedStyle(node);
    const rect = node.getBoundingClientRect();
    return { writingMode: style.writingMode, width: rect.width, height: rect.height };
  });
  if (!volumeLayout.writingMode.startsWith("vertical") || volumeLayout.height <= volumeLayout.width) throw new Error(`volume slider is not vertical: ${JSON.stringify(volumeLayout)}`);
  await page.waitForTimeout(800);
  await page.locator("video").evaluate((node) => {
    node.dataset.playCalls = "0";
    node.dataset.pauseCalls = "0";
    node.play = () => { node.dataset.playCalls = String(Number(node.dataset.playCalls || 0) + 1); return Promise.resolve(); };
    node.pause = () => { node.dataset.pauseCalls = String(Number(node.dataset.pauseCalls || 0) + 1); };
  });
  await page.locator("video").dblclick({ position: { x: 80, y: 80 } });
  await page.waitForTimeout(350);
  const doubleClickCalls = await page.locator("video").evaluate((node) => ({ play: node.dataset.playCalls, pause: node.dataset.pauseCalls }));
  if (doubleClickCalls.play !== "0" || doubleClickCalls.pause !== "0") throw new Error(`desktop double-click also toggled playback: ${JSON.stringify(doubleClickCalls)}`);
  await page.evaluate(() => document.fullscreenElement ? document.exitFullscreen() : undefined);
  await page.getByRole("button", { name: "字幕", exact: true }).hover();
  // 现行字幕菜单将烧录字幕标记为“高保真排版”（旧的“高保真动画渲染”文案已废弃）。
  const fidelityBadges = page.getByText("高保真排版", { exact: true });
  if (await fidelityBadges.count() < 1) throw new Error("complex subtitle rendering badge is missing");
  await fidelityBadges.nth(0).waitFor({ state: "visible" });
  await page.screenshot({ path: fileURLToPath(new URL("watch-episode-picker-desktop.png", output)), fullPage: true });
  await page.locator(".watch-info h1").hover();
  await page.locator('.control-popover[aria-label="字幕"]').waitFor({ state: "hidden" });
  await episodeButtons.nth(1).click();
  await page.waitForURL("**episode=2**", { timeout: 15_000 });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

{
  const { context, page, errors } = await openPlayer(390, 844);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
  if (overflow) throw new Error("mobile player has horizontal overflow");
  if (await page.locator(".watch-episode-grid button").count() !== 13) throw new Error("mobile episode picker is incomplete");
  // Let the initial source/autoplay effect settle before replacing play().
  await page.waitForTimeout(800);
  await page.locator("video").evaluate((video) => {
    video.dataset.playCalls = "0";
    video.dataset.pauseCalls = "0";
    video.play = () => { video.dataset.playCalls = String(Number(video.dataset.playCalls || 0) + 1); return Promise.resolve(); };
    video.pause = () => { video.dataset.pauseCalls = String(Number(video.dataset.pauseCalls || 0) + 1); };
    video.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
  await page.waitForTimeout(100);
  const callsAfterSingleTap = await page.locator("video").getAttribute("data-play-calls");
  if (callsAfterSingleTap !== "0") throw new Error("mobile single tap unexpectedly toggled playback");
  await page.locator("video").evaluate((video) => video.dispatchEvent(new MouseEvent("click", { bubbles: true })));
  await page.waitForTimeout(100);
  const callsAfterDoubleTap = await page.locator("video").evaluate((video) => Number(video.dataset.playCalls || 0) + Number(video.dataset.pauseCalls || 0));
  if (callsAfterDoubleTap !== 1) throw new Error("mobile double tap did not toggle playback");
  const subtitleButton = page.getByRole("button", { name: "字幕", exact: true });
  const subtitlePopover = page.locator('.control-popover[aria-label="字幕"]');
  await subtitleButton.click();
  await subtitlePopover.waitFor({ state: "visible" });
  await subtitleButton.click();
  await subtitlePopover.waitFor({ state: "hidden" });
  const qualityButton = page.locator('.control-menu-trigger[aria-label^="清晰度"]');
  await qualityButton.click();
  await page.locator('.control-popover[aria-label^="清晰度"]').waitFor({ state: "visible" });
  await qualityButton.click();
  await page.locator('.control-popover[aria-label^="清晰度"]').waitFor({ state: "hidden" });
  const gestureResult = await page.locator(".watch-theater").evaluate(async (theater) => {
    const video = theater.querySelector("video");
    const rect = theater.getBoundingClientRect();
    const emit = (type, x, y, pointerId) => theater.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerType: "touch", pointerId, clientX: x, clientY: y, isPrimary: true }));
    emit("pointerdown", rect.left + rect.width * 0.25, rect.top + rect.height * 0.65, 41);
    emit("pointermove", rect.left + rect.width * 0.25, rect.top + rect.height * 0.25, 41);
    emit("pointerup", rect.left + rect.width * 0.25, rect.top + rect.height * 0.25, 41);
    emit("pointerdown", rect.left + rect.width * 0.75, rect.top + rect.height * 0.25, 42);
    emit("pointermove", rect.left + rect.width * 0.75, rect.top + rect.height * 0.65, 42);
    emit("pointerup", rect.left + rect.width * 0.75, rect.top + rect.height * 0.65, 42);
    const reducedVolume = video.volume;
    emit("pointerdown", rect.left + rect.width * 0.5, rect.top + rect.height * 0.5, 43);
    await new Promise((resolve) => setTimeout(resolve, 580));
    const heldRate = video.playbackRate;
    emit("pointerup", rect.left + rect.width * 0.5, rect.top + rect.height * 0.5, 43);
    return { filter: video.style.filter, reducedVolume, heldRate, releasedRate: video.playbackRate };
  });
  if (!gestureResult.filter.includes("brightness(1.5)")) throw new Error(`left-side brightness gesture failed: ${JSON.stringify(gestureResult)}`);
  if (gestureResult.reducedVolume >= 1) throw new Error(`right-side volume gesture failed: ${JSON.stringify(gestureResult)}`);
  if (gestureResult.heldRate !== 2 || gestureResult.releasedRate !== 1) throw new Error(`long-press 2x gesture failed: ${JSON.stringify(gestureResult)}`);
  await page.screenshot({ path: fileURLToPath(new URL("watch-episode-picker-mobile.png", output)), fullPage: true });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

await browser.close();
console.log("complex subtitle and episode picker e2e passed");
