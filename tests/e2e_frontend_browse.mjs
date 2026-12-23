// Isolated UI acceptance. All API traffic is fulfilled by fixtures; production is never mutated.
// PLAYWRIGHT_MODULE=/path/to/playwright/index.mjs node tests/e2e_frontend_browse.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.FRONTEND_TEST_URL || 'http://127.0.0.1:5178';
const output = path.resolve('.local-artifacts/frontend-browse');
await fs.mkdir(output, { recursive: true });
const covers = (await fs.readdir('static/mikan-cover')).filter(name => /\.(png|jpg|webp)$/.test(name)).slice(0, 8);
// Demonstration covers are intentionally not associated with real work titles.
const titles = Array.from({length:8}, (_, i) => `界面示例 ${String(i + 1).padStart(2, '0')}`);
const items = titles.map((title, i) => ({ id: i + 1, title, raw_title: `Original title ${i + 1}`, group_name: '简体中文字幕', cover: `/static/mikan-cover/${covers[i % covers.length]}`, official_completed: i % 2 === 0, user_followed: i < 3, status: i % 3 === 0 ? 'downloading' : 'ok', summary: { expected_count: 12, landed_count: 8 + i % 5 }, qb: { active_count: i % 3 === 0 ? 1 : 0, progress_ratio: .65 }, bangumi_tv: { subject: { rating: { score: 9 - i * .2 } } }, episode_statuses: Array.from({length:12},(_, j) => ({ episode: j + 1, status: j < 8 ? 'complete' : 'not_aired' })) }));
const jobs = ['running', 'waiting_input', 'failed', 'succeeded', 'canceling'].map((status, i) => ({id: String(i), title: ['正在更新片库', '番剧匹配需要确认', '下载源暂时不可用', '媒体扫描完成', '正在安全取消'][i], status, type: 'scan', percent: i === 3 ? 100 : 40, message: '后台任务会自动保存进度', cancelable: true}));
const browser = await chromium.launch({headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
const failures = [];
try {
  for (const width of [1440, 1024, 768, 390, 320]) {
    const context = await browser.newContext({viewport:{width,height:1000}, reducedMotion:'reduce'});
    const page = await context.newPage();
    page.on('pageerror', e => failures.push(e.message));
    let preferences = {};
    await page.route('**/static/**', async route => {
      const file = path.resolve('.' + new URL(route.request().url()).pathname);
      try { await route.fulfill({path:file}); } catch { await route.fulfill({path:path.resolve('static/monitor-hero.png')}); }
    });
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url());
      let data = {ok:true};
      if (url.pathname.endsWith('/auth/state')) data = {ok:true, initialized:true, authenticated:true,user:{id:'ui-test',username:'我的追番空间',role:'user',permissions:[],is_admin:false}};
      else if (url.pathname.endsWith('/preferences')) {
        if(route.request().method() === 'PATCH') preferences = {...preferences,...route.request().postDataJSON()};
        data = {ok:true,preferences};
      } else if (url.pathname.endsWith('/catalog')) data = {ok:true,items};
      else if (url.pathname.endsWith('/jobs')) data = {ok:true,jobs};
      else if (url.pathname.endsWith('/watch-progress')) data = {ok:true,items:{one:{bangumi_id:1,episode:4,file:0,position:560,duration:1440,updated_at:20},two:{bangumi_id:2,episode:2,file:0,position:220,duration:1440,updated_at:10}}};
      else if (url.pathname.endsWith('/user-follow')) return route.fulfill({status:403,json:{detail:'权限不足，请联系管理员升级权限'}});
      else if (url.pathname.endsWith('/events')) return route.fulfill({status:200,contentType:'text/event-stream',body:': fixture\n\n'});
      await route.fulfill({json:data});
    });
    await page.goto(base + '/library');
    await page.locator('.anime-card').last().waitFor();
    await page.evaluate(() => document.fonts.ready);
    await page.locator('.library-heading-art').evaluate(el => el.decode());
    assert.equal(await page.locator('.library-heading-art').evaluate(el => el.naturalWidth === 640 && el.src.endsWith('/static/liquid-glass-library-art.png')),true);
    assert.equal(await page.locator('.anime-card').count(),8);
    const checkOverflow = async () => {
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
      if (overflow) {
        console.log(await page.evaluate(() => [...document.querySelectorAll('body *')].filter(el => el.getBoundingClientRect().right > innerWidth + 1).slice(0,15).map(el => ({tag:el.tagName,cls:el.className,right:el.getBoundingClientRect().right,width:el.getBoundingClientRect().width}))));
        await page.screenshot({path:`${output}/overflow-${width}.png`,fullPage:true});
      }
      assert.equal(overflow,false,`horizontal overflow at ${width} on ${page.url()}`);
    };
    await checkOverflow();
    assert.equal(await page.locator('html').evaluate(el => getComputedStyle(el).getPropertyValue('--accent').trim()), '#8acdf3');
    assert.match(await page.locator('.anime-card').first().evaluate(el => getComputedStyle(el).backdropFilter), /blur/);
    await page.screenshot({path:`${output}/library-${width}.png`,fullPage:true});
    await page.getByRole('textbox',{name:'搜索片库',exact:true}).fill('示例 01');
    await page.waitForFunction(() => document.querySelectorAll('.anime-card').length === 1);
    assert.equal(new URL(page.url()).searchParams.get('q'),'示例 01');
    await page.getByRole('button',{name:'清除搜索',exact:true}).click();
    await page.getByRole('button',{name:'已完结',exact:true}).click();
    await page.waitForFunction(() => document.querySelectorAll('.anime-card').length === 4);
    await page.getByRole('button',{name:'清除筛选',exact:true}).click();
    await page.waitForFunction(() => document.querySelectorAll('.anime-card').length === 8);
    await page.getByRole('combobox',{name:'片库排序'}).selectOption('rating');
    assert.equal(await page.locator('.anime-title-link').first().textContent(),titles[0]);
    await page.getByRole('textbox',{name:'搜索片库',exact:true}).fill('不存在的作品');
    await page.getByRole('heading',{name:'这里还没有符合条件的番剧'}).waitFor();
    await page.locator('.empty-illustration').evaluate(el => el.decode());
    assert.equal(await page.locator('.empty-illustration').evaluate(el => el.naturalWidth === 288 && el.src.endsWith('/static/liquid-glass-empty-state.png')),true);
    await checkOverflow();
    if (width === 390 || width === 1440) await page.screenshot({path:`${output}/empty-${width}.png`,fullPage:true});
    await page.locator('.library-results-bar .clear-filters').click();
    await page.locator('.anime-card .card-actions button').first().click();
    await page.getByRole('alert').waitFor();
    assert.match(await page.getByRole('alert').textContent(), /权限不足/);
    await page.route('**/__missing-cover.png', route => route.fulfill({status:404,body:''}));
    await page.locator('.anime-cover img').first().evaluate(el => { el.src = '/__missing-cover.png'; });
    await page.waitForFunction(() => {
      const img = document.querySelector('.anime-cover img');
      return img.src.endsWith('/static/monitor-hero.png') && img.naturalWidth > 0;
    });
    await page.locator('.anime-title-link').first().focus();
    assert.equal(await page.locator('.anime-title-link').first().evaluate(el => document.activeElement === el),true);
    await page.goto(base + '/tasks');
    await page.locator('.task-row').last().waitFor();
    await page.getByRole('button',{name:/需关注/}).click();
    assert.equal(await page.locator('.task-row').count(),2);
    await page.getByRole('button',{name:/进行中/}).click();
    assert.equal(await page.locator('.task-row').count(),2);
    assert.match(await page.locator('.task-list').textContent(),/取消中/);
    await checkOverflow();
    await page.screenshot({path:`${output}/tasks-${width}.png`,fullPage:true});
    await page.route('**/api/v1/jobs', route => route.fulfill({status:503,json:{detail:'任务服务暂时不可用'}}));
    await page.getByRole('button',{name:'刷新',exact:true}).click();
    await page.getByRole('heading',{name:'暂时无法读取任务'}).waitFor();
    assert.equal(await page.getByRole('heading',{name:'暂时没有后台任务'}).count(),0);
    await context.close();
    console.log(`PASS ${width}px: layout, search URL, filters, reset, sort, empty state, action failure, focus, task attention`);
  }
  assert.deepEqual(failures,[]);
} finally { await browser.close(); }
console.log(`Screenshots: ${output}`);
