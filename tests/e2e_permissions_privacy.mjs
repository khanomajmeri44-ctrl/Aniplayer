import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const adminToken = process.env.AB_MONITOR_ADMIN_SESSION;
const userToken = process.env.AB_MONITOR_USER_SESSION;
if (!adminToken || !userToken) throw new Error("admin and user sessions are required");
const base = process.env.ANIPLAYER_E2E_BASE || "http://127.0.0.1:7894";
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });

async function pageFor(token, url) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  await page.goto(base + url, { waitUntil: "domcontentloaded" });
  return { context, page };
}

{
  const { context, page } = await pageFor(adminToken, "/account");
  await page.locator(".settings-tabs").waitFor({ state: "visible", timeout: 30_000 });
  const usersTab = page.getByRole("button", { name: "用户管理", exact: true });
  if (await usersTab.count() !== 1) throw new Error("user management tab is missing");
  await usersTab.click();
  await page.waitForFunction(() => document.querySelectorAll(".permission-groups-modern").length > 0);
  if (await page.getByText("上传字幕", { exact: true }).count() < 1) throw new Error("subtitle upload permission is missing");
  if (await page.getByText("在线搜索字幕", { exact: true }).count() < 1) throw new Error("subtitle search permission is missing");
  if (await page.getByText("每日流量限制", { exact: true }).count() < 1) throw new Error("daily traffic limit control is missing");
  await context.close();
}

{
  const { context, page } = await pageFor(userToken, "/library/19");
  await page.locator(".detail-facts").waitFor({ state: "visible", timeout: 30_000 });
  if (await page.locator(".desktop-diagnostic").count() !== 0) throw new Error("non-admin detail exposes server diagnostics");
  await context.close();
}

{
  const { context, page } = await pageFor(userToken, "/watch?bangumi_id=19&episode=1&file=0");
  const subtitleButton = page.getByRole("button", { name: "字幕", exact: true });
  await subtitleButton.click();
  if (await page.getByText("上传本地字幕", { exact: true }).count() !== 0) throw new Error("subtitle upload is visible without permission");
  if (await page.getByText("自动搜索中文字幕", { exact: true }).count() !== 0) throw new Error("subtitle search is visible without permission");
  await context.close();
}

await browser.close();
console.log("permissions and privacy e2e passed");
