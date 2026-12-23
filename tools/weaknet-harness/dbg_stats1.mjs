import { createRequire } from "node:module";
import fs from "node:fs/promises";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const session = JSON.parse(await fs.readFile("/home/example/Documents/Codex/aniplayer/.weaknet/session.json", "utf8"));
const base = session.base, cookie = session.cookie, bangumiId = session.items[0].id;
const browser = await chromium.launch({ headless: true, executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", args: ["--autoplay-policy=no-user-gesture-required", "--mute-audio"] });
const ctx = await browser.newContext();
await ctx.addCookies([{ name: "ab_monitor_session", value: cookie, url: base }]);
const page = await ctx.newPage();
page.on("pageerror", (e) => console.log("PAGE-ERR:", String(e).slice(0, 150)));
page.on("console", (m) => { if (m.type() === "error") console.log("CONSOLE-ERR:", m.text().slice(0, 150)); });
const cdp = await ctx.newCDPSession(page);
await cdp.send("Network.enable");
await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 150, downloadThroughput: 3 * 131072, uploadThroughput: -1 });
await page.goto(`${base}/watch?bangumi_id=${bangumiId}&episode=1&file=0&autoplay=1`, { waitUntil: "domcontentloaded" });
await page.waitForSelector("video", { timeout: 15_000 });
for (let i = 0; i < 20; i += 1) {
  await page.waitForTimeout(2_000);
  const s = await page.evaluate(() => {
    const v = document.querySelector("video");
    const m = window.__aniplayerMetrics;
    const q = v?.getVideoPlaybackQuality?.();
    const tail = (m?.events || []).slice(-4).map((e) => e.kind).join("|");
    return `t=${v?.currentTime.toFixed(2)} paused=${v?.paused} frames=${q?.totalVideoFrames ?? 0} preload=${v?.preload} | ${tail}`;
  });
  console.log(`s${i}: ${s}`);
  const done = await page.evaluate(() => { const v = document.querySelector("video"); return Boolean(v && !v.paused && v.currentTime > 3); });
  if (done) { console.log("STARTED OK"); break; }
}
await browser.close();
