// Run after the Web build with Playwright available to Node. All requests are
// served by this test. There is no running server, real session or remote origin.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright");
const dist = process.env.ANIPLAYER_E2E_DIST || fileURLToPath(new URL("../frontend-dist", import.meta.url));
const base = "https://detail.invalid";
const locales = { "zh-Hans": "zh-CN", "zh-Hant": "zh-TW", ja: "ja", en: "en" };
const widths = [1024, 1100, 1101, 1280, 1366, 1440, 1799, 1800, 1920, 2560];
const long = "StudioAnimationNetwork".repeat(3);
const items = [
  { title: "海上日记", raw_title: "A Voyage", group_name: "Studio" },
  { title: long, raw_title: "Summer_" + long, group_name: long },
  { title: "遠い日の思い出".repeat(5), group_name: "A", fansub_distribution: [
    { start: 1, end: 2, state: "complete", groups: [long, "B"] },
  ] },
].map((item, i) => ({
  ...item, id: i + 1, status: "downloading", episode_statuses: [], host_save_path: "/shows/" + long,
  summary: { landed_count: 0, expected_count: 12 },
  bangumi_tv: { expected_count: 12, aired_count: 4, subject: { id: 5, summary: i ? "Synopsis " + long : "Synopsis" } },
}));

async function mock(route, language) {
  const url = new URL(route.request().url());
  if (url.origin !== base) return route.abort();
  const path = url.pathname;
  if (path.startsWith("/api/")) {
    const user = { id: "demo", username: "demo", is_admin: true, permissions: [] };
    const data = {
      "/api/v1/auth/state": { authenticated: true, initialized: true, user },
      "/api/v1/catalog": { items },
      "/api/v1/preferences": { preferences: { ui_language: language } },
    };
    return route.fulfill({ json: { ok: true, ...(data[path] || { items: [], jobs: [], rooms: [] }) } });
  }
  if (path.startsWith("/library")) return route.fulfill({ path: join(dist, "index.html") });
  if (/^\/assets\/[\w.-]+$/.test(path)) return route.fulfill({ path: join(dist, path) });
  return route.fulfill({ contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="300"/>' });
}

function overflowChecks() {
  const errors = [];
  if (document.documentElement.scrollWidth > innerWidth + 1) errors.push("page");
  const hero = document.querySelector(".detail-hero");
  const back = hero.querySelector(".detail-back").getBoundingClientRect();
  if (back.bottom > hero.querySelector("img").getBoundingClientRect().top + 1) errors.push("back overlaps poster");
  const text = ".detail-title, .detail-title h1, .detail-title p, .detail-facts, .detail-facts dd, .detail-summary p";
  for (const el of document.querySelectorAll(text + ", .detail-actions > *")) {
    const rect = el.getBoundingClientRect();
    if (!rect.width || rect.right > innerWidth + 1 || rect.left < -1 || el.scrollWidth > el.clientWidth + 1) {
      errors.push(el.className || el.tagName);
    }
  }
  return errors;
}

const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
const failures = [];
let measured = 0;
try {
  for (const reducedMotion of ["reduce", "no-preference"]) {
    for (const [language, locale] of Object.entries(locales)) {
      const ctx = await browser.newContext({ locale, reducedMotion, serviceWorkers: "block" });
      await ctx.route("**/*", route => mock(route, language));
      await ctx.addInitScript(() => localStorage.setItem("setup-wizard-dismissed", "1"));
      const page = await ctx.newPage();
      page.setDefaultTimeout(7000);
      page.on("pageerror", error => failures.push(error.name));
      for (const item of items) {
        await page.goto(base + "/library/" + item.id, { waitUntil: "domcontentloaded" });
        await page.locator(".detail-facts dd").first().waitFor();
        assert.equal(await page.locator(".detail-title h1").textContent(), item.title);
        assert.ok(await page.locator(".detail-actions button").count() >= 2);
        assert.equal(await page.locator("html").getAttribute("lang"), locale);
        await page.evaluate(() => document.fonts.ready);
        if (reducedMotion === "reduce") {
          // Resizing a plain box must take effect immediately. A tiny positive
          // global duration implicitly enables transitions on all layout properties.
          const resized = await page.evaluate(() => {
            const box = document.body.appendChild(document.createElement("div"));
            box.style.cssText = "position:fixed; width:20px; height:1px";
            const before = box.offsetWidth;
            box.style.width = "120px";
            const after = box.offsetWidth;
            box.remove();
            return after - before;
          });
          if (resized !== 100) failures.push({ language, issue: "unexpected width transition" });
        }
        for (const width of widths) {
          await page.setViewportSize({ width, height: 900 });
          await page.waitForFunction(w => innerWidth === w, width);
          const errors = await page.evaluate(overflowChecks);
          measured++;
          if (errors.length) failures.push({ language, reducedMotion, id: item.id, width, errors });
        }
        await page.locator(".detail-back").press("Enter");
        await page.waitForURL(base + "/library");
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
console.log(JSON.stringify({ measured, failures: failures.length, examples: failures.slice(0, 5) }));
assert.equal(measured, 2 * items.length * widths.length * Object.keys(locales).length);
assert.equal(failures.length, 0);
