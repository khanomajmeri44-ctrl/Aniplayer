// Isolated acceptance: every API request is intercepted; no model or production writes.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.FRONTEND_TEST_URL || 'http://127.0.0.1:5178';
const output = path.resolve('.local-artifacts/agent-chat');
await fs.mkdir(output,{recursive:true});
const browser = await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
const errors = [];
try {
for (const width of [1440,1024,768,390,320]) {
  const context = await browser.newContext({viewport:{width,height:900},reducedMotion:'reduce'});
  const page = await context.newPage();
  page.on('pageerror',e=>errors.push(e.message));
  const now = Date.now()/1000;
  const threads = [{id:'old',title:'周末想看轻松的动画',created_at:now-100,updated_at:now-100},
    ...Array.from({length:36},(_,index)=>({id:`history-${index}`,title:`历史会话 ${index}`,created_at:now-index-200,updated_at:now-index-200}))];
  const runs = [{id:'old-run',thread_id:'old',job_id:'old-job',status:'completed',created_at:now-100,updated_at:now-99,query:'找治愈动画',result:{answer:'可以先从喜欢的氛围开始。\n\n**节奏舒缓**，还是更偏向轻松喜剧？',items:[],log:[{kind:'think',text:'PRIVATE_REASONING'},{kind:'tool',text:'已核对作品资料'}]}}];
  const messages = {old:[{id:'old-u',thread_id:'old',role:'user',content:'周末想看轻松的动画',created_at:now-100,citations:[]}]};
  let sends = [], cancels = 0, failNext = false, agentReads=0, confirmations=[];
  runs[0].result.items=[{key:'fixture-1',title:'检索示例作品',year:2024,rating_score:8.1,rating_total:800,confidence:.9,reason:'与本轮偏好相关的示例结果',sources:['bangumi'],locally_available:false,bangumi_subject_id:1,citations:[{label:'资料来源',url:'https://bangumi.tv/subject/1'},{label:'unsafe',url:'javascript:alert(1)'}],action:{id:'proposal-1',type:'agent_source_discovery',label:'查找并下载',state:'ready',source_label:'确认后查找符合要求的资源'}}];
  await page.route('**/static/**',async route=>{
    try {await route.fulfill({path:path.resolve('.'+new URL(route.request().url()).pathname)});} catch {await route.fulfill({status:404,body:''});}
  });
  await page.route('**/api/**',async route=>{
    const req=route.request(), p=new URL(req.url()).pathname;
    let data={ok:true};
    if(p.includes('/agent/')) agentReads++;
    if(p.endsWith('/auth/state')) data={ok:true,initialized:true,authenticated:true,user:{id:'tester',username:'观影者',is_admin:true,permissions:[]}};
    else if(p.endsWith('/preferences')) data={ok:true,preferences:{}};
    else if(p.endsWith('/events')) return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    else if(p.endsWith('/jobs')) data={ok:true,jobs:[]};
    else if(p.endsWith('/calendar') || p.endsWith('/catalog') || p.endsWith('/discover/search') || p.endsWith('/discover/browse')) data={ok:true,items:[]};
    else if(p.endsWith('/watch-rooms')) data={ok:true,rooms:[]};
    else if(p.endsWith('/agent/threads')) data={ok:true,threads};
    else if(p.includes('/agent/threads/')) {const id=p.split('/').at(-1);data={ok:true,thread:threads.find(t=>t.id===id),messages:messages[id]||[],latest_run:runs.find(r=>r.thread_id===id)||null};}
    else if(p.endsWith('/agent/runs')) data={ok:true,runs};
    else if(p.endsWith('/confirm')) {confirmations.push({path:p,body:req.postDataJSON()});data={ok:true,job:{id:'confirmed-job'}};}
    else if(p.endsWith('/cancel')) {const r=runs.find(r=>r.id===p.split('/').at(-2));r.status='canceled';cancels++;data={ok:true,run:r};}
    else if(p.includes('/agent/runs/')) data={ok:true,run:runs.find(r=>r.id===p.split('/').at(-1))};
    else if(p.endsWith('/discover/ai-search')) {
      const body=req.postDataJSON();sends.push(body);
      if(failNext){failNext=false;return route.fulfill({status:503,json:{detail:'测试网络暂时不可用'}});}
      const id=body.thread_id||'new';
      if(!threads.some(t=>t.id===id))threads.unshift({id,title:body.content,created_at:now,updated_at:now});
      const r={id:'new-run-'+sends.length,thread_id:id,job_id:'new-job',status:'researching',created_at:now+sends.length,updated_at:now+sends.length,query:body.content,result:{log:[{kind:'tool',text:'正在核对作品资料'}]}};
      runs.unshift(r);messages[id]=[...(messages[id]||[]),{id:'u'+sends.length,thread_id:id,role:'user',content:body.content,citations:[],created_at:now}];
      data={ok:true,thread_id:id,run:r};
    }
    await route.fulfill({json:data});
  });
  const overflow=async()=>assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`overflow ${width}`);
  await page.goto(base+'/discover');
  await page.locator('.discover-page').waitFor();
  assert.equal(await page.locator('.agent-composer').count(),0);
  assert.equal(agentReads,0,'Discover must not poll agent data');
  await page.locator('a[href="/agent"]:visible').click();
  await page.getByRole('heading',{name:'今天，想看什么故事？'}).waitFor();
  await overflow();
  const layout = await page.evaluate(() => {
    const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
    const list = document.querySelector('.agent-history-list');
    return {shell:document.querySelector('.app-shell').classList.contains('agent-shell'),
      page:rect('.agent-chat-page'),composer:rect('.agent-composer'),
      listHeight:list.clientHeight,listScrollHeight:list.scrollHeight,documentHeight:document.documentElement.scrollHeight};
  });
  assert.equal(layout.shell,true,'Agent route must activate its viewport layout');
  assert.ok(layout.page.bottom<=900 && layout.composer.bottom<=900,`Agent workspace stays inside viewport at ${width}px`);
  if(width>760)assert.ok(layout.listScrollHeight>layout.listHeight,'long history must scroll inside the sidebar');
  await page.screenshot({path:`${output}/welcome-${width}.png`,fullPage:true});
  if(width<=760)await page.getByRole('button',{name:'打开历史会话'}).click();
  await page.getByRole('textbox',{name:'搜索历史会话'}).fill('找不到');
  await page.getByText('没有匹配的会话',{exact:true}).waitFor();
  await page.getByRole('textbox',{name:'搜索历史会话'}).fill('');
  await page.locator('.agent-history-list button').first().click();
  await page.getByText('节奏舒缓',{exact:true}).waitFor();
  assert.equal(await page.getByText('PRIVATE_REASONING',{exact:true}).count(),0);
  assert.equal(await page.locator('.chat-turn.assistant').count(),1);
  assert.equal(await page.getByRole('link',{name:'unsafe',exact:true}).count(),0);
  await page.getByRole('button',{name:'查找并下载',exact:true}).click();
  await page.getByRole('button',{name:'已提交后台任务',exact:true}).waitFor();
  assert.equal(confirmations.length,1);
  assert.equal(confirmations[0].body.run_id,'old-run');
  assert.equal(confirmations[0].body.proposal_id,'proposal-1');
  await page.screenshot({path:`${output}/recommendation-${width}.png`,fullPage:true});
  await page.reload();
  await page.getByText('节奏舒缓',{exact:true}).waitFor();
  await page.locator('.agent-chat-header button[aria-label="新对话"]').click();
  await page.getByRole('heading',{name:'今天，想看什么故事？'}).waitFor();
  assert.equal(await page.locator('.chat-turn').count(),0);
  const input=page.getByRole('textbox',{name:'发送给 Agent'});
  await input.fill('评分七分以上的科幻动画');
  await input.dispatchEvent('keydown',{key:'Enter',code:'Enter',isComposing:true});
  assert.equal(sends.length,0,'IME confirmation must not send');
  await input.press('Shift+Enter');
  assert.equal(sends.length,0);
  await input.fill('评分七分以上的科幻动画');
  failNext=true;
  await input.press('Enter');
  await page.getByRole('alert').filter({hasText:'测试网络'}).waitFor();
  await page.getByRole('button',{name:'发送消息'}).click();
  await page.getByRole('button',{name:'停止回答'}).waitFor();
  assert.equal(sends.length,2);
  assert.equal(sends[0].client_action_key,sends[1].client_action_key,'uncertain retry must keep idempotency key');
  assert.equal(sends[1].content,'评分七分以上的科幻动画');
  assert.equal(sends[1].local_search,true);
  await page.reload();
  await page.getByRole('button',{name:'停止回答'}).waitFor();
  await page.screenshot({path:`${output}/conversation-${width}.png`,fullPage:true});
  await overflow();
  const box=await input.boundingBox();assert.ok(box.y+box.height<=900,'composer stays in viewport');
  await page.getByRole('button',{name:'停止回答'}).click();
  await page.getByText('本次回答已停止，可以继续补充需求。',{exact:true}).waitFor();
  assert.equal(cancels,1);
  await input.fill('换一批轻松的作品');
  await input.press('Enter');
  await page.getByRole('button',{name:'停止回答'}).waitFor();
  const finished=runs[0];finished.status='completed';finished.result={answer:'已根据新的条件整理好了。',items:[]};
  messages[finished.thread_id].push({id:'finished-a',thread_id:finished.thread_id,role:'assistant',content:finished.result.answer,citations:[],payload:{run_id:finished.id,items:[]},created_at:now+10});
  await page.getByText('已根据新的条件整理好了。',{exact:true}).waitFor();
  assert.equal(await page.getByText('已根据新的条件整理好了。',{exact:true}).count(),1,'completed polling and persisted messages must reconcile');
  if(width<=760){await page.getByRole('button',{name:'打开历史会话'}).click();await page.keyboard.press('Shift+Tab');
    assert.equal(await page.locator('.agent-sidebar').evaluate(el=>el.contains(document.activeElement)),true);
    await page.keyboard.press('Tab');
    assert.equal(await page.getByRole('button',{name:'关闭侧栏'}).evaluate(el=>el===document.activeElement),true);
    await page.keyboard.press('Escape');assert.equal(await page.locator('.history-open').count(),0);}
  console.log(`PASS ${width}px: navigation, history, reload, new chat, IME, retry, cancel, viewport`);
  await context.close();
}
assert.deepEqual(errors,[]);
} finally {await browser.close();}
