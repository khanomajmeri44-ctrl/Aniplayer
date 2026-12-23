import { createRequire } from "node:module";
import fs from "node:fs/promises";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const session = JSON.parse(await fs.readFile("/home/example/Documents/Codex/aniplayer/.weaknet/session.json", "utf8"));
const base = session.base, cookie = session.cookie, bangumiId = session.items[0].id;
const http = async (p, init = {}) => { const r = await fetch(`${base}${p}`, { ...init, headers: { "Content-Type": "application/json", Cookie: `ab_monitor_session=${cookie}`, ...(init.headers || {}) } }); const t = await r.text(); try { return { status: r.status, ok: r.ok, payload: JSON.parse(t) }; } catch { return { status: r.status, ok: r.ok, payload: t }; } };
const auth = (await http("/api/v1/auth/state")).payload;
const browser = await chromium.launch({ headless: true, executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] });
const mode = process.argv[2] || "subtitles";

// 通用页面工厂
const mk = async (netCfg) => {
  const ctx = await browser.newContext();
  await ctx.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
  const page = await ctx.newPage();
  page.__ctx = ctx;
  page.__cdp = await ctx.newCDPSession(page);
  await page.__cdp.send("Network.enable");
  await page.__cdp.send("Network.emulateNetworkConditions", { offline: false, latency: netCfg.latency || 0, downloadThroughput: netCfg.mbps ? netCfg.mbps * 131072 : -1, uploadThroughput: -1 });
  return page;
};

if (mode === "subtitles") {
  await http("/api/v1/watch-progress", { method: "PUT", body: JSON.stringify({ bangumi_id: bangumiId, episode: 1, file: 0, position: 0, duration: 0 }) });
  const page = await mk({ latency: 40, mbps: 10 });
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=1&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(9_000);
  const trig = page.locator('.control-menu-trigger[aria-label^="字幕"]');
  const tb = await trig.boundingBox();
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2);
  await page.waitForTimeout(500);
  await page.locator(".control-popover button", { hasText: "zh" }).first().evaluate((n) => n.click());
  await page.waitForTimeout(2_000);
  await page.locator(".seek-control input").evaluate((el) => { el.value = "5.5"; el.dispatchEvent(new Event("input", { bubbles: true })); });
  await page.locator(".seek-control input").evaluate((el) => { el.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true })); });
  for (let i = 0; i < 8; i += 1) {
    await page.waitForTimeout(600);
    const s = await page.evaluate(() => {
      const v = document.querySelector("video");
      const out = [];
      for (let k = 0; k < v.textTracks.length; k += 1) {
        const t = v.textTracks[k];
        const active = t.activeCues && t.activeCues.length > 0 ? t.activeCues[0].text : null;
        out.push(`track${k} mode=${t.mode} active=${active ? active.slice(0, 12) : "none"}`);
      }
      return `t=${v.currentTime.toFixed(2)} | ${out.join(" | ")}`;
    });
    console.log(`s${i}: ${s}`);
  }
  await page.__ctx.close();
}

if (mode === "watchroom") {
  await http("/api/v1/watch-progress", { method: "PUT", body: JSON.stringify({ bangumi_id: bangumiId, episode: 1, file: 0, position: 0, duration: 0 }) });
  await http("/api/v1/preferences", { method: "PATCH", body: JSON.stringify({ player_playback_mode: "auto" }) });
  const host = await mk({ latency: 40, mbps: 10 });
  await host.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=1&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  for (let i = 0; i < 15; i += 1) {
    await host.waitForTimeout(1_500);
    const ok = await host.evaluate(() => { const v = document.querySelector("video"); return Boolean(v && !v.paused && v.currentTime > 2); });
    if (ok) break;
  }
  console.log("host decoded; state:", await host.evaluate(() => { const v = document.querySelector("video"); return `t=${v.currentTime.toFixed(1)} paused=${v.paused}`; }));
  await host.locator(".watch-room-button").click();
  await host.locator('input[maxlength="40"]').fill("调试房间");
  await host.locator("button", { hasText: "创建房间" }).click();
  await host.waitForTimeout(2_000);
  const roomUrl = host.url();
  const guest = await mk({ latency: 250, mbps: 1.5 });
  await guest.goto(`${roomUrl}&autoplay=1`, { waitUntil: "domcontentloaded" });
  for (let i = 0; i < 30; i += 1) {
    await guest.waitForTimeout(2_000);
    const s = await Promise.all([host.evaluate(() => { const v = document.querySelector("video"); return `host t=${v.currentTime.toFixed(1)} paused=${v.paused}`; }), guest.evaluate(() => { const v = document.querySelector("video"); return `guest t=${v.currentTime.toFixed(1)} paused=${v.paused} hud=${[...document.querySelectorAll(".room-sync-hud")].map((n) => n.textContent.slice(0, 20)).join("/")}`; })]);
    console.log(`j${i}: ${s[0]} ${s[1]}`);
    const g = await guest.evaluate(() => { const v = document.querySelector("video"); return v && !v.paused && v.currentTime > 2; });
    if (g) break;
  }
  // host seek +15
  await host.locator(".seek-control input").evaluate((el) => { el.value = String(Math.min(Number(el.max), Number(el.value) + 15)); el.dispatchEvent(new Event("input", { bubbles: true })); });
  await host.locator(".seek-control input").evaluate((el) => { el.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true })); });
  for (let i = 0; i < 12; i += 1) {
    await host.waitForTimeout(2_000);
    const s = await Promise.all([host.evaluate(() => { const v = document.querySelector("video"); return `host t=${v.currentTime.toFixed(1)} paused=${v.paused}`; }), guest.evaluate(() => { const v = document.querySelector("video"); return `guest t=${v.currentTime.toFixed(1)} paused=${v.paused}`; })]);
    console.log(`k${i}: ${s[0]} ${s[1]}`);
  }
  await host.__ctx.close(); await guest.__ctx.close();
}

if (mode === "5b") {
  const root = "/home/example/Documents/Codex/aniplayer/.weaknet/root/transcode-cache";
  await http("/api/transcode/active").then(async ({ payload }) => { for (const row of payload.items || []) await http("/api/transcode/stop", { method: "POST", body: JSON.stringify({ key: row.key, client_id: "teardown-0001" }) }); });
  const fs2 = await import("node:fs");
  for (const d of fs2.readdirSync(root)) fs2.rmSync(`${root}/${d}`, { recursive: true, force: true });
  await http("/api/v1/watch-progress", { method: "PUT", body: JSON.stringify({ bangumi_id: bangumiId, episode: 3, file: 0, position: 0, duration: 0 }) });
  const page = await mk({ latency: 40, mbps: 10 });
  page.on("request", (r) => { if (r.url().includes("transcode/start") && r.method() === "POST") console.log("START-BODY:", r.postData()?.slice(0, 140)); });
  await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=3&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(2_500);
  const offset = 75;
  await page.locator(".seek-control input").evaluate((el, v) => { el.value = String(v); el.dispatchEvent(new Event("input", { bubbles: true })); }, offset);
  await page.locator(".seek-control input").evaluate((el) => { el.dispatchEvent(new KeyboardEvent("keyup", { key: "End", bubbles: true })); });
  for (let i = 0; i < 25; i += 1) {
    await page.waitForTimeout(3_000);
    const { payload } = await http("/api/transcode/active");
    const rows = [];
    for (const row of payload.items || []) {
      const st = await http(`/api/transcode/status?key=${encodeURIComponent(row.key)}&client_id=probe-client-0001`);
      rows.push(`${row.key.slice(0, 6)}:${st.payload?.status}:s${st.payload?.source?.start_time}:u${st.payload?.transcoded_until}`);
    }
    const v = await page.evaluate(() => { const x = document.querySelector("video"); return `t=${x.currentTime.toFixed(1)} paused=${x.paused}`; });
    console.log(`p${i}: ${v} | ${rows.join(" ") || "no-active"}`);
  }
  await page.__ctx.close();
}
await browser.close();
