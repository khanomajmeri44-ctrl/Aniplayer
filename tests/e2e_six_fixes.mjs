import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const token = process.env.AB_MONITOR_TEST_SESSION;
if (!token) throw new Error("AB_MONITOR_TEST_SESSION is required");
const base = process.env.ANIPLAYER_E2E_BASE || "http://127.0.0.1:7894";
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });

async function pageFor() {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  return { context, page, errors };
}

{
  const { context, page, errors } = await pageFor();
  await page.route("**/api/mikan/calendar**", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: true, items: [] }) }));
  await page.goto(`${base}/discover`, { waitUntil: "networkidle" });
  await page.getByText("当前列表没有番剧", { exact: true }).waitFor({ state: "visible" });
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

{
  const { context, page, errors } = await pageFor();
  await page.goto(`${base}/account`, { waitUntil: "networkidle" });
  await page.getByRole("button", { name: "用户管理" }).click();
  await page.locator(".permission-groups-modern").first().waitFor({ state: "visible" });
  await page.getByRole("button", { name: "字幕" }).click();
  await page.getByRole("button", { name: "管理与批量导入字体" }).click();
  await page.getByText("字体库", { exact: true }).waitFor({ state: "visible" });
  if (page.url().includes("legacy")) throw new Error("font management still uses legacy UI");
  await page.getByRole("button", { name: "智能追番" }).click();
  await page.route("**/api/settings/test-ai", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ok: true, message: "模型可用，测试请求已成功返回。", elapsed_ms: 12 }) }));
  await page.getByRole("button", { name: "测试模型可用性" }).click();
  await page.getByText("模型可用，测试请求已成功返回。", { exact: true }).waitFor({ state: "visible" });
  const gone = await page.request.get(`${base}/legacy`);
  if (gone.status() !== 410) throw new Error(`legacy UI status is ${gone.status()}`);
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

{
  const { context, page, errors } = await pageFor();
  await page.goto(`${base}/library/17`, { waitUntil: "networkidle" });
  // 现行详情页用 .episode-media-card（带状态类）渲染剧集；未落盘集对应 missing / upcoming / not_aired。
  const unavailable = page.locator(".episode-media-card.upcoming, .episode-media-card.missing, .episode-media-card.not_aired");
  await unavailable.first().click();
  await page.getByRole("button", { name: "本地换源" }).click();
  await page.locator(".local-replacement-modern").waitFor({ state: "visible" });
  if (page.url().includes("legacy")) throw new Error("local replacement still uses legacy UI");
  if (errors.length) throw new Error(errors.join(" | "));
  await context.close();
}

await browser.close();
console.log("e2e six fixes passed");
