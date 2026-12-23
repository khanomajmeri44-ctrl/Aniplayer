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
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
});

async function newPage(width = 1440, height = 900) {
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  return { context, page, errors };
}

{
  const { context, page, errors } = await newPage();
  await page.goto(`${base}/library`, { waitUntil: "networkidle" });
  await page.locator(".anime-card").first().waitFor({ state: "visible" });
  const cards = await page.locator(".anime-card").count();
  if (cards < 10) throw new Error(`catalog unexpectedly short: ${cards}`);
  const poster = page.locator(".anime-cover img").first();
  await poster.evaluate((node) => node.decode());
  if (!await poster.evaluate((node) => node.naturalWidth > 0)) throw new Error("poster did not load");

  const followed = page.locator(".card-actions button.followed").first();
  await followed.waitFor({ state: "visible" });
  const followStyle = await followed.evaluate((node) => ({
    color: getComputedStyle(node).color,
    fill: getComputedStyle(node.querySelector("svg")).fill,
  }));
  if (!followStyle.color.includes("36, 111, 156") || followStyle.fill === "none") {
    throw new Error(`followed heart is not solid blue: ${JSON.stringify(followStyle)}`);
  }

  const ongoing = page.locator(".anime-card").filter({ hasText: "尼古喵喵" });
  await ongoing.waitFor({ state: "visible" });
  const badge = (await ongoing.locator(".card-badges span").last().textContent())?.trim() || "";
  if (!badge.startsWith("下次更新:")) throw new Error(`ongoing badge is incorrect: ${badge}`);
  await page.screenshot({ path: fileURLToPath(new URL("library-fixes.png", output)), fullPage: true });
  if (errors.length) throw new Error(`library console errors: ${errors.join(" | ")}`);
  await context.close();
}

{
  const { context, page, errors } = await newPage();
  await page.goto(`${base}/library/17`, { waitUntil: "networkidle" });
  // 现行详情页用 .episode-media-card（带状态类）渲染剧集，旧的 .episode-chip 已不存在。
  await page.locator(".episode-media-card.upcoming").first().click();
  await page.getByRole("button", { name: "云端换源" }).click();
  await page.locator(".replacement-modern").waitFor({ state: "visible", timeout: 30_000 });
  await page.locator(".replacement-groups button").first().waitFor({ state: "visible", timeout: 30_000 });
  await page.waitForFunction(() => !document.querySelector(".replacement-preview-modern")?.textContent?.includes("正在读取"), undefined, { timeout: 45_000 });
  if (!page.url().includes("/library/17")) throw new Error("cloud replacement left the detail page");
  await page.screenshot({ path: fileURLToPath(new URL("cloud-replacement-modern.png", output)), fullPage: true });
  if (errors.length) throw new Error(`cloud replacement console errors: ${errors.join(" | ")}`);
  await context.close();
}

{
  const { context, page, errors } = await newPage();
  await page.goto(`${base}/discover`, { waitUntil: "networkidle" });
  const firstCard = page.locator(".mikan-card").first();
  await firstCard.waitFor({ state: "visible", timeout: 30_000 });
  const image = firstCard.locator("img");
  const imageState = await image.evaluate((node) => ({ src: node.getAttribute("src"), width: node.naturalWidth }));
  if (!imageState.src?.includes("/static/mikan-cover/") || imageState.width <= 0) throw new Error(`discover cover did not load: ${JSON.stringify(imageState)}`);
  await firstCard.click();
  await page.locator(".discover-title").waitFor({ state: "visible", timeout: 30_000 });
  if (!page.url().endsWith("/discover")) throw new Error("discover detail unexpectedly navigated away");
  await page.route("**/api/v1/subscriptions", async (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: true, job: { id: "e2e", type: "subscribe", status: "queued", percent: 0, title: "e2e" } }) }));
  await page.getByRole("button", { name: "追番", exact: true }).click();
  await page.locator(".success-note").waitFor({ state: "visible", timeout: 10_000 });
  await page.screenshot({ path: fileURLToPath(new URL("discover-fixed.png", output)), fullPage: true });
  if (errors.length) throw new Error(`discover console errors: ${errors.join(" | ")}`);
  await context.close();
}

{
  const { context, page, errors } = await newPage();
  await page.goto(`${base}/library/17`, { waitUntil: "networkidle" });
  await page.locator(".episode-media-card.upcoming").first().click();
  await page.getByRole("button", { name: "本地换源" }).click();
  // 本地换源已改为现代弹窗（.local-replacement-modern），不再跳转旧版 /legacy 工作流。
  await page.locator(".local-replacement-modern").waitFor({ state: "visible", timeout: 30_000 });
  if (!page.url().includes("/library/17")) throw new Error("local replacement left the detail page");
  if (page.url().includes("/legacy")) throw new Error("local replacement opened legacy workflow");
  if (errors.length) throw new Error(`local replacement console errors: ${errors.join(" | ")}`);
  await context.close();
}

{
  const { context, page, errors } = await newPage();
  await page.goto(`${base}/account`, { waitUntil: "networkidle" });
  await page.locator(".settings-tabs").getByRole("button", { name: "字幕" }).click();
  // 现行账户页中“管理与批量导入字体”是按钮（不再是链接），字体管理是内置“字体库”面板，
  // 旧的 #settingsPanel / data-settings-tab 结构已不存在。
  await page.getByRole("button", { name: "管理与批量导入字体" }).click();
  await page.getByRole("heading", { name: "字体库", exact: true }).waitFor({ state: "visible", timeout: 30_000 });
  if (page.url().includes("/legacy")) throw new Error("font management opened legacy UI");
  if (errors.length) throw new Error(`font management console errors: ${errors.join(" | ")}`);
  await context.close();
}

await browser.close();
console.log("library status, source replacement, poster, follow and font management checks passed");
