// Receipt inspection must be explicit and verifiable against the rendered baseline.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const labels = {planning:'规划',edit:'编辑',repair:'修正'};
const ranges = {planning:'规划检索',edit:'编辑窗口',repair:'修正窗口'};
const statuses = {recorded:'远程登记',unavailable:'记录缺失',none:'未登记请求'};
const range = s=>s.characters?'L'+s.start+':'+s.start_column+' – L'+s.end+':'+s.end_column:'空文件';
const button = (root,name)=>root.getByRole('button',{name,exact:true});

async function check(page,url,out,fixtures,screen) {
  const {token,cases,raw} = fixtures;
  const loads = [], issues = [];
  let mismatch, captured;
  await page.context().route('**/*',async route=>{
    const req = route.request(), u = new URL(req.url());
    if (req.method()==='GET' && u.origin===url) {
      if (u.pathname.endsWith('/attempts')) loads.push(req.url());
      if (mismatch===req.url()) {
        // Use the genuine loopback response; change one model event number only.
        mismatch = null;
        const response = await route.fetch({maxRedirects:0});
        captured = await response.json();
        const stale = structuredClone(captured);
        stale.attempts[0].seq++;
        return route.fulfill({json:stale});
      }
      return route.continue();
    }
    issues.push([req.method(),u.pathname]);
    return route.abort('blockedbyclient');
  });
  page.on('pageerror',err=>issues.push(err.message));
  page.on('response',r=>{
    if (r.status()>=400 && !(r.status()===401 && r.url()===url+'/api/session')) {
      issues.push([new URL(r.url()).pathname,r.status()]);
    }
  });
  const trigger = button(page,'核对请求范围');
  const modal = page.getByRole('dialog',{name:'请求范围',exact:true});
  const status = modal.getByRole('status');
  const group = modal.getByRole('group',{name:'请求阶段',exact:true});
  const fits = async loc=>assert(await loc.evaluate(el=>{
    const r = el.getBoundingClientRect();
    return document.documentElement.scrollWidth<=innerWidth && r.left>=-1 &&
      r.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
  }),'overflow on '+screen);
  const shot = async (label,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await fits(modal);
    await fits(focus);
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'attempts-'+label+'-'+screen+'.jpg'),bytes);
  };
  const inspectStage = async (stage,first)=>{
    const tab = button(group,labels[stage.stage]);
    assert((await tab.innerText()).includes('事件 #'+stage.seq));
    if (!first) await tab.click();
    assert.equal(await tab.getAttribute('aria-pressed'),'true');
    const section = modal.getByRole('region',{name:ranges[stage.stage],exact:true});
    await section.waitFor();
    await fits(section);
    assert.equal(await section.locator('.ev-span').count(),stage.spans.length);
    for (const span of stage.spans) {
      const name = '查看原文 '+span.path+' '+range(span);
      const row = section.locator('.ev-span').filter({has:button(page,name)});
      assert.equal(await row.count(),1,name);
      assert.equal(await row.locator('.ev-pin').count(),Number(span.pinned));
      assert((await row.innerText()).includes(span.characters.toLocaleString('zh-CN')+' 字符'));
      const summary = row.locator('summary');
      assert((await summary.innerText()).includes(span.sha256.slice(0,10)));
      await summary.click();
      await row.getByText(span.sha256,{exact:true}).waitFor();
      await fits(row);
    }
    return section;
  };
  let calls = 0;
  for (const [name,item] of Object.entries(cases)) {
    const jump = async (region,span,label=range(span))=>{
      const name = '查看原文 '+span.path+' '+label;
      await region.getByRole('button',{name,exact:true}).click();
      await modal.waitFor({state:'detached'});
      await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
      const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
      assert.equal(params.get('repo'),item.repo_id);
      assert.equal(params.get('path'),span.path);
      if (!span.characters) {
        await page.getByText('空文件',{exact:true}).waitFor();
        return;
      }
      assert.equal(params.get('start'),String(span.start));
      assert.equal(params.get('end'),String(span.end));
      const rows = page.locator('.source-row.highlighted');
      await rows.first().waitFor();
      assert.equal(await rows.count(),span.end-span.start+1);
      assert.equal(await rows.first().locator('.gutter').textContent(),String(span.start));
      assert.equal(await rows.last().locator('.gutter').textContent(),String(span.end));
      // Inclusive columns are Unicode code points, not JS UTF-16 code units. A span
      // may cover the LF after the last visible line or only part of that line.
      const lines = await rows.locator('code').allTextContents();
      const text = lines.map((line,i)=>Array.from(line+'\n').slice(
        i===0?span.start_column-1:0, i===lines.length-1?span.end_column:undefined
      ).join('')).join('');
      assert.equal(Array.from(text).length,span.characters);
      assert.equal(createHash('sha256').update(text,'utf8').digest('hex'),span.sha256);
    };

    const root = url+'/api/tasks/'+item.task_id;
    const api = root+'/attempts';
    const hash = new URLSearchParams({repo:item.repo_id,page:'task',task:item.task_id,tab:calls?'events':'plan'});
    const events = page.waitForResponse(r=>r.url()===root+'/events');
    await page.goto(url+'/#'+hash);
    if (!calls) {
      await page.getByLabel('访问密钥').fill(token);
      await button(page,'登录').click();
      await page.locator('.panel.plan').waitFor();
      assert.equal(await trigger.count(),0,'entry belongs to the event log only');
      await button(page,'运行轨迹').click();
    }
    const trace = await (await events).json();
    if (item.status!=='unavailable') {
      assert.deepEqual(trace.filter(e=>e.kind==='model').map(e=>e.seq),item.attempts.map(a=>a.seq));
    }
    await page.locator('.timeline').waitFor();
    await trigger.waitFor();
    await fits(trigger);
    assert.equal(loads.length,calls,'network prefetch');
    let open = trigger;
    if (name==='repair') {
      mismatch = api;
      await trigger.click();
      const error = modal.getByRole('alert');
      await error.waitFor();
      assert.match(await error.innerText(),/不一致/);
      assert.deepEqual(captured,item);
      assert.equal(await group.count(),0);
      assert.equal(await modal.locator('.ev-span').count(),0);
      assert.equal(loads.length,++calls);
      await shot('mismatch',error);
      open = button(modal,'重试');
    }
    const pending = page.waitForResponse(r=>r.url()===api);
    await open.click();
    const response = await pending;
    assert.equal(response.status(),200);
    assert.deepEqual(await response.json(),item);
    assert.equal(loads.length,++calls);
    await status.waitFor();
    assert.equal((await status.innerText()).trim(),statuses[item.status]);
    const details = modal.locator('summary').filter({hasText:'完整摘要'});
    await details.click();
    for (const hash of [item.revision,item.context_digest]) await modal.getByText(hash,{exact:true}).waitFor();
    await details.click();
    const text = await modal.innerText();
    assert(!text.includes(raw) && !text.includes('excluded.py'));
    if (item.status==='recorded') {
      assert(text.includes('登记不代表送达或计费'));
      assert.equal(await group.getByRole('button').count(),item.attempts.length);
      let section;
      for (const [index,stage] of item.attempts.entries()) {
        section = await inspectStage(stage,index===0);
        if (name==='repair' && stage.stage==='edit') await shot('edit',section);
      }
      await shot(name,section);
      const spans = item.attempts.at(-1).spans;
      await jump(section,spans.find(s=>name==='success'?!s.characters:s.pinned));
    } else {
      assert.equal(await group.count(),0);
      assert.equal(await modal.locator('.ev-span').count(),0);
      assert.equal(await modal.getByRole('button',{name:/^查看原文 /}).count(),0);
      await shot(name,status);
      await page.keyboard.press('Escape');
      await modal.waitFor({state:'detached'});
    }
    assert.equal(loads.length,calls,'implicit request during review');
  }
  assert.equal(calls,6);
  assert.deepEqual(issues,[]);
}

(async()=>{
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const data = JSON.parse(fs.readFileSync(0,'utf8'));
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    for (const [screen,viewport] of [['desktop',{width:1280,height:900}],['mobile',{width:390,height:844}]]) {
      const page = await browser.newPage({viewport,serviceWorkers:'block'});
      page.setDefaultTimeout(6500);
      try {
        await check(page,url,out,data,screen);
        console.log(screen+': 5 receipts, mismatched sequence + retry, hashes and source jumps passed.');
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
