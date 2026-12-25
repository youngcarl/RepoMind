// Synthetic local app; assert the UI keeps useful diagnostics, never raw replies.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const stages = {planning:'规划',edit:'编辑',repair:'修正'};
const compact = text=>text.replace(/\s/g,'');

async function check(page,url,out,data,screen) {
  const {token,rows,raw} = data;
  const issues = [];
  const mismatched = rows.find(r=>r.label==='mismatch').id;
  let altered = false, snapshot;
  await page.context().route('**/*',async route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      // One corrupt field in this disposable task must not create a plausible
      // looking overrun. Leave persisted metadata and the other jobs intact.
      if (u.pathname==='/api/tasks/'+mismatched || u.pathname==='/api/tasks') {
        const response = await route.fetch({maxRedirects:0});
        const body = await response.json();
        for (const item of Array.isArray(body)?body:[body]) {
          if (item.id===mismatched && item.diagnosis?.budget) {
            item.diagnosis.budget.over_by += 100;
            altered = true;
          }
        }
        if (Array.isArray(body)) snapshot = body;
        return route.fulfill({json:body});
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
  page.on('console',m=>{if (m.text().includes(raw)) issues.push('unsafe console output');});
  const region = name=>page.getByRole('region',{name,exact:true});
  const button = name=>page.getByRole('button',{name,exact:true});
  const diagnosis = region('任务诊断');
  const timeline = page.locator('.timeline');
  const safe = async loc=>{
    assert(!(await page.content()).includes(raw),'raw reply leaked to the page');
    assert(await loc.evaluate(el=>{
      const r = el.getBoundingClientRect();
      return document.documentElement.scrollWidth<=innerWidth && r.left>=-1 &&
        r.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
    }),'overflow on '+screen);
  };
  const shot = async (name,loc)=>{
    await page.evaluate(()=>document.fonts.ready);
    await loc.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await safe(loc);
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'stop-'+name+'-'+screen+'.jpg'),bytes);
  };
  const blocked = diagnosis.getByRole('group',{name:'发送前拦截'});
  const attempts = page.getByRole('dialog',{name:'请求范围',exact:true});
  const retry = page.getByRole('dialog',{name:'重试任务',exact:true});
  const agree = retry.getByRole('checkbox',{name:'确认远程重试'});
  const confirm = button('确认重试');
  const fmt = n=>n.toLocaleString('zh-CN');
  for (const [i,row] of rows.entries()) {
    const hash = new URLSearchParams({repo:row.repo,page:'task',task:row.id,tab:'events'});
    const api = url+'/api/tasks/'+row.id;
    const traceRequest = page.waitForResponse(r=>r.url()===api+'/events');
    await page.goto(url+'/#'+hash);
    if (!i) {
      await page.getByLabel('访问密钥').fill(token);
      await button('登录').click();
    }
    const trace = await (await traceRequest).json();
    const task = snapshot.find(t=>t.id===row.id);
    assert.equal(task.id,row.id);
    assert.equal(task.usage.calls,row.calls);
    assert.equal(task.context_digest,row.scope);
    assert.equal(task.status,'failed');
    assert(!task.retry_id && !task.diff);
    if (row.label==='mismatch') {
      assert(altered);
      assert.notEqual(task.diagnosis.budget.over_by,row.diagnosis.budget.over_by);
    } else assert.deepEqual(task.diagnosis,row.diagnosis);
    const {code,title,stage,budget,action} = row.diagnosis;
    await diagnosis.getByText(code,{exact:true}).waitFor();
    await timeline.locator('li:last-child .event-kind').filter({hasText:'failed'}).waitFor();
    await safe(diagnosis);
    assert.deepEqual(await timeline.locator('li > p').allTextContents(),row.messages);
    const facts = trace.filter(e=>e.kind==='model');
    assert.equal(facts.length,row.calls);
    assert.equal(trace.filter(e=>e.kind==='usage').length,row.calls);
    const totals = compact(await page.locator('.usage').innerText());
    assert(totals.includes('输入'+13*row.calls+'tokens') && totals.includes('输出'+2*row.calls+'tokens'));
    assert.equal(await button('评审变更').count(),0);
    const text = compact(await diagnosis.innerText());
    assert(text.includes(compact(title)) && text.includes(compact(action)));
    if (row.label==='legacy' || row.label==='mismatch') {
      assert.equal(await blocked.count(),0);
      assert(!text.includes('本步未发出请求') && !text.includes('业务JSON'));
      if (row.label==='legacy') await shot('legacy',diagnosis);
      continue;
    }
    await blocked.waitFor();
    for (const part of [stages[stage]+'阶段·发送前拦截','本步未发出请求，未登记额度',
      '业务JSON'+fmt(budget.characters)+'/'+fmt(budget.limit)+'字符',
      '超出'+fmt(budget.over_by)+'字符','源码JSON'+fmt(budget.source_json)+'字符']) {
      assert(text.includes(part),'missing '+part+': '+text);
    }
    if (stage==='repair') {
      assert(text.includes('修正附加'+fmt(budget.repair_extra)+'字符'));
      assert.equal(await timeline.locator('.prior-check-label').count(),1);
      assert((await page.locator('.checks').innerText()).includes('修正前检查'));
    } else assert(!text.includes('修正附加'));
    await shot(stage,diagnosis);

    const received = page.waitForResponse(r=>r.url()===api+'/attempts');
    await button('核对请求范围').click();
    const report = await (await received).json();
    assert.equal(report.context_digest,row.scope);
    assert.equal(report.revision,row.revision);
    assert.deepEqual(report.attempts.map(a=>a.seq),facts.map(e=>e.seq));
    assert.deepEqual(report.attempts.map(a=>a.stage),['planning','edit'].slice(0,row.calls));
    const tabs = attempts.getByRole('group',{name:'请求阶段'});
    await tabs.waitFor();
    assert.equal(await tabs.getByRole('button').count(),row.calls);
    assert.equal(await tabs.getByRole('button',{name:stages[stage],exact:true}).count(),0);
    const hashes = attempts.locator('summary').filter({hasText:'完整摘要'});
    await hashes.click();
    for (const hash of [row.scope,row.revision]) {
      await attempts.getByText(hash,{exact:true}).waitFor();
    }
    await hashes.click();
    if (stage==='repair') {
      await tabs.getByRole('button',{name:'编辑',exact:true}).click();
      await attempts.getByRole('region',{name:'编辑窗口'}).waitFor();
      await shot('attempts',tabs);
    }
    await page.keyboard.press('Escape');
    await attempts.waitFor({state:'detached'});

    // Cancellation discards consent; opening the same dialog again starts clean.
    for (const grant of [true,false]) {
      await button('重试任务').click();
      await retry.waitFor();
      assert(!await agree.isChecked() && await confirm.isDisabled());
      const note = retry.getByRole('note');
      await note.waitFor();
      assert((await note.innerText()).includes('重试沿用原外发范围，仍可能超限'));
      if (grant) {
        if (stage==='edit') await shot('retry',retry);
        await agree.check();
        assert(await confirm.isEnabled());
      }
      await button('暂不重试').click();
      await retry.waitFor({state:'detached'});
    }
  }
  assert(altered);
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
        console.log(screen+': edit/repair stops, attempt receipts, retry consent, legacy and mismatch fallback passed.');
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
