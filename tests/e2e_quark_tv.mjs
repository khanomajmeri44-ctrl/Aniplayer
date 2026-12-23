// Isolated UI acceptance: all API calls are fixtures; no production account changes.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const QRCode = (await import('../frontend/node_modules/qrcode/lib/index.js')).default;
const qr = (await QRCode.toDataURL('https://example.test/qr-fixture')).split(',')[1];
const out = path.resolve('.local-artifacts/quark-tv-ui');
await fs.mkdir(out, { recursive: true });
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
try {
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 1000 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let generated = 0, polled = 0, mode = 'pending';
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url());
      let data = { ok: true };
      if (url.pathname.endsWith('/auth/state')) data = { ok: true, initialized: true, authenticated: true, user: { id: 'ui-admin', username: '测试管理员', is_admin: true, permissions: ['settings.manage'], role: 'admin' } };
      else if (url.pathname === '/api/settings') data = { ok: true, services: { quark_enabled: true }, ai: {}, subtitles: {}, danmaku: {}, metadata: {} };
      else if (url.pathname.endsWith('/media-roots')) data = { ok: true, items: [] };
      else if (url.pathname.endsWith('/tv/qr')) { generated++; data = { ok: true, qr_data: qr, session_id: `session-${generated}` }; }
      else if (url.pathname.endsWith('/tv/poll')) {
        polled++;
        assert.equal(route.request().postDataJSON().session_id, `session-${generated}`);
        data = { ok: mode === 'ok', status: mode, message: mode === 'expired' ? '二维码已过期，请重新生成并扫码' : 'TV 登录成功，OpenList QuarkTV 已配置' };
      } else if (url.pathname.endsWith('/events')) return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': fixture\n\n' });
      await route.fulfill({ json: data });
    });
    await page.goto((process.env.FRONTEND_TEST_URL || 'http://127.0.0.1:5179') + '/account?tab=services');
    await page.getByRole('button', { name: '生成登录二维码', exact: true }).click();
    await page.getByAltText('夸克 TV 登录二维码').waitFor();
    assert.ok(polled >= 1, 'poll starts as soon as QR is shown');
    await page.screenshot({ path: `${out}/qr-${width}.png`, fullPage: true });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    mode = 'expired';
    await page.getByRole('status').filter({ hasText: '二维码已过期' }).waitFor();
    assert.equal(await page.getByAltText('夸克 TV 登录二维码').count(), 0);
    const stopped = polled;
    await page.waitForTimeout(3500);
    assert.equal(polled, stopped);
    mode = 'ok';
    await page.getByRole('button', { name: '生成登录二维码', exact: true }).click();
    await page.getByRole('status').filter({ hasText: 'TV 登录成功' }).waitFor();
    assert.equal(await page.getByAltText('夸克 TV 登录二维码').count(), 0);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ width, generated, polled, expiredStops: true, sessionBinding: true, success: true }));
    await page.close();
  }
} finally { await browser.close(); }
