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

async function verifyViewport(width, height, name) {
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addCookies([{ name: "ab_monitor_session", value: token, url: base }]);
  const page = await context.newPage();
  const consoleErrors = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await page.goto(`${base}/watch?bangumi_id=1&episode=1&file=0`, { waitUntil: "networkidle" });
  await page.locator(".modern-controls").waitFor({ state: "visible" });

  const pageStyle = await page.locator(".watch-page").evaluate((node) => getComputedStyle(node).backgroundImage);
  if (!pageStyle.includes("linear-gradient")) throw new Error(`${name}: white theme background missing`);

  for (const label of ["字幕", "清晰度", "倍速"]) {
    const trigger = page.getByRole("button", { name: label, exact: true });
    await trigger.hover();
    const menu = trigger.locator("..").locator(".control-popover");
    await menu.waitFor({ state: "visible" });
    const boxes = await Promise.all([trigger.boundingBox(), menu.boundingBox()]);
    if (!boxes[0] || !boxes[1] || boxes[1].y + boxes[1].height > boxes[0].y + 2) {
      throw new Error(`${name}: ${label} menu is not anchored above its button`);
    }
  }

  const viewportState = await page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }));
  if (viewportState.width > viewportState.client + 1) throw new Error(`${name}: horizontal overflow`);
  await page.screenshot({ path: fileURLToPath(new URL(`watch-${name}.png`, output)), fullPage: true });

  const response = await page.goto(`${base}/legacy-entry?target=subtitles`, { waitUntil: "networkidle" });
  if (!response || response.status() !== 200 || !page.url().includes("/legacy#subtitles")) {
    throw new Error(`${name}: legacy subtitle redirect failed`);
  }
  const auth = await page.evaluate(async () => (await fetch("/api/auth/state")).json());
  if (!auth.authenticated || auth.user?.username !== "duo0621") throw new Error(`${name}: legacy session was not preserved`);
  if (consoleErrors.length) throw new Error(`${name}: console errors: ${consoleErrors.join(" | ")}`);
  await context.close();
}

await verifyViewport(1440, 900, "desktop");
await verifyViewport(390, 844, "mobile");
await browser.close();
console.log("watch UI and legacy session checks passed");
