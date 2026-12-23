// Isolated UI acceptance: all API responses are fixtures; no production writes.
import { createRequire } from "node:module";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
const { chromium } = createRequire(import.meta.url)("playwright");
const base = process.env.ANIPLAYER_TEST_BASE || "http://127.0.0.1:5186";
const out = new URL("../.local-artifacts/episode-numbering/", import.meta.url);
await fs.mkdir(out, { recursive: true });
const entries = [
  { id: 7, title: "测试番剧 第四季", season: 4, kind: "tv", label: "第 4 季", landed_count: 2, expected_count: 13 },
  { id: 8, title: "测试番剧 第三季", season: 3, kind: "tv", label: "第 3 季", landed_count: 1, expected_count: 12 },
];
const media = (id) => id === 7 ? [
  { episode: 83, display_episode: 11, official_episode: 11, name: "重逢", status: "complete", kind: "tv", playable: true, file: 0 },
  { episode: 84, display_episode: 12, official_episode: 12, name: "约定", status: "complete", kind: "tv", playable: true, file: 0 },
] : [{ episode: 49, display_episode: 1, official_episode: 49, name: "启程", status: "complete", kind: "tv", playable: true, file: 0 }];
const items = entries.map((entry) => ({ ...entry, raw_title: "Season example", group_name: "测试字幕组",
  series_key: "example", series_title: "测试番剧", series_entries: entries, series_entry_count: 2,
  installment_kind: "tv", installment_label: entry.label, status: "partial", official_completed: false,
  summary: { landed_count: entry.landed_count, expected_count: entry.expected_count },
  bangumi_tv: { subject: { name_cn: entry.title, summary: "按季度显示；资源编号仍然保留。" } },
  episode_statuses: media(entry.id).map((ep) => ({ ...ep, video_files: [{ index: 0, name: "video.mkv" }] })),
}));
const progress = { "7:83:0": { bangumi_id: 7, episode: 83, file: 0, position: 420, duration: 1440, updated_at: Date.now() / 1000 } };
const browser = await chromium.launch({ headless: true, channel: "chrome", executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
try {
  for (const [width, height] of [[1440, 1000], [390, 844]]) {
    const context = await browser.newContext({ viewport: { width, height } });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let preferences = { danmaku_enabled: false };
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      const p = url.pathname;
      let payload = { ok: true, items: [], jobs: [] };
      if (p === "/api/v1/auth/state") payload = { ok: true, authenticated: true, initialized: true,
        user: { id: "test", username: "tester", role: "user", enabled: true, is_admin: false, permissions: ["monitor.view", "video.play"] } };
      else if (p === "/api/v1/catalog") payload = { ok: true, items };
      else if (p === "/api/v1/preferences") {
        if (route.request().method() === "PATCH") preferences = { ...preferences, ...route.request().postDataJSON() };
        payload = { ok: true, preferences };
      } else if (/\/library\/\d+\/episodes$/.test(p)) {
        const id = Number(p.split("/")[4]);
        payload = { ok: true, items: media(id), series_entries: entries, series_key: "example", installment_label: entries.find((e) => e.id === id).label };
      } else if (p === "/api/v1/watch-progress") payload = { ok: true, items: progress };
      else if (p === "/api/v1/watch-progress/item") payload = { ok: true, item: progress["7:83:0"] };
      else if (p === "/api/video/meta") payload = { ok: true, title: "测试番剧", episode: Number(url.searchParams.get("episode")), duration: 1440,
        file: { index: 0, name: "video.mkv", size: 400000000, height: 1080, codec_name: "h264" } };
      else if (p.includes("/subtitles")) payload = { ok: true, subtitles: [] };
      else if (p.includes("transcode")) payload = { ok: true, ready: false, status: "queued", key: "fixture" };
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload) });
    });
    await page.route("**/static/**", (route) => route.fulfill({ status: 200, contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#cae8f8"/></svg>' }));
    await page.goto(`${base}/library/7`);
    await page.locator(".episode-media-card").first().waitFor();
    assert.match(await page.locator(".episode-media-title").first().innerText(), /^11\. 重逢/);
    assert.match(await page.locator(".episode-media-card").first().getAttribute("data-middle-href"), /episode=83&file=0/);
    assert.equal(await page.locator('.installment-picker button').count(), 2);
    await page.screenshot({ path: new URL(`detail-${width}.png`, out).pathname, fullPage: true });
    await page.locator(".episode-media-card").first().click();
    await page.locator(".watch-episode-grid button").first().waitFor();
    assert.match(page.url(), /episode=83/);
    assert.equal(await page.locator(".watch-episode-grid button").first().innerText(), "11");
    assert.match(await page.locator(".watch-meta-facts").innerText(), /第 11 集/);
    await page.screenshot({ path: new URL(`player-${width}.png`, out).pathname, fullPage: true });
    await page.locator(".watch-episode-grid button").nth(1).click();
    await page.waitForURL(/episode=84/);
    await page.locator('.watch-episode-tabs[aria-label="季度选择"] button').filter({ hasText: "第 3 季" }).click();
    await page.waitForURL(/bangumi_id=8&episode=49/);
    await page.waitForFunction(() => document.querySelector(".watch-episode-grid button")?.textContent === "1");
    assert.equal(await page.locator(".watch-episode-grid button").first().innerText(), "1");
    assert.deepEqual(errors, []);
    console.log(`PASS ${width}x${height}: season labels, episode links, playback selection and installment switching`);
    await context.close();
  }
} finally { await browser.close(); }
