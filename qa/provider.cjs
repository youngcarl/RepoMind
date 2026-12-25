// Synthetic local app; assert the UI keeps useful diagnostics, never raw replies.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const stages = {planning:'规划',edit:'编辑',repair:'修正'};
const compact = text=>text.replace(/\s/g,'');

async function check(page,url,out,data,screen) {
  const {token,rows,usage,counts,raw} = data;
  const issues = [];
  await page.context().route('**/*',route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') return route.continue();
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
    fs.writeFileSync(path.join(out,'provider-'+name+'-'+screen+'.jpg'),bytes);
  };
  for (const [i,row] of rows.entries()) {
    const hash = new URLSearchParams({repo:row.repo,page:'task',task:row.id,tab:'events'});
    await page.goto(url+'/#'+hash);
    if (!i) {
      await page.getByLabel('访问密钥').fill(token);
      await button('登录').click();
    }
    const {code,title,stage,action} = row.diagnosis;
    await diagnosis.getByText(code,{exact:true}).waitFor();
    await timeline.locator('li:last-child .event-kind').filter({hasText:'failed'}).waitFor();
    await safe(diagnosis);
    const n = row.stage;
    const text = compact(await diagnosis.innerText());
    for (const phrase of [title,action,stages[stage]+'阶段终止','未生成可评审补丁',
      '已登记'+n+'次请求','完整回报'+n+'/'+n]) {
      assert(text.includes(compact(phrase)),code+' missing '+phrase);
    }
    assert.deepEqual(await timeline.locator('li > p').allTextContents(),row.messages);
    const checks = page.locator('.checks');
    const badge = timeline.locator('li > div > small.prior-check-label');
    assert.equal(await badge.count(),Number(n===3));
    assert.equal((await checks.locator('h3').innerText()).trim(),n===3?'修正前检查':'验证结果');
    if (n===3) {
      assert.equal(await badge.innerText(),'修正前检查');
      assert((await checks.innerText()).includes('并非本次修正的验证结果'));
      assert.equal(await checks.locator('.check.failed').count(),1);
      await safe(checks);
    }
    const totals = compact(await page.locator('.usage').innerText());
    assert(totals.includes('输入'+13*n+'tokens') && totals.includes('输出'+2*n+'tokens'));
    assert.equal(await page.locator('.diff').count(),0);
    assert.equal(await button('检查提案依赖').count(),0);
    assert.equal(await button('评审变更').count(),0);
    if (i===0 || i===1 || i===5 || i===6) await shot(row.adapter+'-'+stage,diagnosis);
    if (i===2) {
      await shot('timeline',timeline.locator('li').last());
      await shot('checks',checks);
    }
  }

  const response = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/insights');
  await page.goto(url+'/#page=insights&repo='+rows[0].repo);
  const stats = await (await response).json();
  assert.equal(stats.total,rows.length);
  assert.equal(stats.statuses.failed,rows.length);
  assert.equal(stats.retries,0);
  assert.deepEqual(stats.usage,usage);
  const block = region('失败诊断');
  await block.waitFor();
  assert.equal(await block.locator('li').count(),Object.keys(counts).length);
  for (const [code,count] of Object.entries(counts)) {
    const entry = block.locator('li').filter({hasText:code});
    assert.equal(await entry.locator('b').innerText(),String(count));
    assert.equal(await entry.locator('strong').innerText(),rows.find(r=>r.diagnosis.code===code).diagnosis.title);
  }
  await shot('insights',block);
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
        console.log(screen+': 9 failure pages, transcripts, usage and 4 aggregated codes passed.');
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
