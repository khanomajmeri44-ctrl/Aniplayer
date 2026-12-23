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

async function pageFor(width, height) {
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  return { context, page, errors };
}

{
  const { context, page, errors } = await pageFor(1440, 900);
  await page.goto(`${base}/library/19`, { waitUntil: "domcontentloaded" });
  await page.getByRole("button", { name: "返回片库" }).waitFor({ state: "visible" });
  await page.getByRole("button", { name: /播放/ }).waitFor({ state: "visible" });
  await page.locator(".episode-media-card").first().waitFor({ state: "visible", timeout: 30_000 });
  const count = await page.locator(".episode-media-card").count();
  if (count < 12) throw new Error(`episode cards missing: ${count}`);
  await page.waitForFunction(() => (document.querySelector(".episode-media-card img")?.naturalWidth || 0) > 0, undefined, { timeout: 30_000 });
  const image = await page.locator(".episode-media-card img").first().evaluate((node) => ({ width: node.naturalWidth, src: node.getAttribute("src") }));
  if (image.width <= 0 || !image.src?.includes("thumbnail")) throw new Error(`episode thumbnail failed: ${JSON.stringify(image)}`);
  await page.screenshot({ path: fileURLToPath(new URL("episode-list-desktop.png", output)), fullPage: true });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

{
  const { context, page, errors } = await pageFor(1360, 820);
  await page.goto(`${base}/watch?bangumi_id=19&episode=1&file=0`, { waitUntil: "domcontentloaded" });
  await page.locator(".watch-info img").waitFor({ state: "visible", timeout: 30_000 });
  await page.waitForFunction(() => !document.querySelector(".watch-info img")?.getAttribute("src")?.includes("monitor-hero"), undefined, { timeout: 30_000 });
  await page.waitForFunction(() => (document.querySelector(".watch-info img")?.naturalWidth || 0) > 0, undefined, { timeout: 30_000 });
  const poster = await page.locator(".watch-info img").evaluate((node) => ({ width: node.naturalWidth, src: node.getAttribute("src") }));
  if (poster.width <= 0 || poster.src?.includes("monitor-hero")) throw new Error(`watch poster failed: ${JSON.stringify(poster)}`);
  await page.locator(".watch-theater").hover();
  const volume = await page.locator(".volume-control > button").boundingBox();
  const subtitle = await page.getByRole("button", { name: "字幕" }).boundingBox();
  if (!volume || !subtitle || Math.abs(volume.y - subtitle.y) > 2 || Math.abs(volume.height - subtitle.height) > 2) throw new Error(`volume control misaligned: ${JSON.stringify({ volume, subtitle })}`);
  const subtitleButton = page.getByRole("button", { name: "字幕" });
  await subtitleButton.hover();
  const popover = page.locator('.control-popover[aria-label="字幕"]');
  await popover.waitFor({ state: "visible" });
  await popover.hover();
  if (!(await popover.isVisible())) throw new Error("subtitle popover disappeared across hover bridge");
  await page.getByText("上传本地字幕", { exact: true }).waitFor({ state: "visible" });
  await page.getByText("自动搜索中文字幕", { exact: true }).waitFor({ state: "visible" });
  await page.screenshot({ path: fileURLToPath(new URL("player-controls-desktop.png", output)), fullPage: true });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

{
  const { context, page, errors } = await pageFor(390, 844);
  await page.goto(`${base}/library/19`, { waitUntil: "domcontentloaded" });
  await page.locator(".episode-media-grid").waitFor({ state: "visible", timeout: 30_000 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1);
  if (overflow) throw new Error("mobile detail has horizontal overflow");
  await page.screenshot({ path: fileURLToPath(new URL("episode-list-mobile.png", output)), fullPage: true });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

await browser.close();
console.log("player/detail e2e passed");
