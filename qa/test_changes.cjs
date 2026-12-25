// Reviewer view: proposal data must be requested explicitly and remain read-only.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const button = (root,name)=>root.getByRole('button',{name,exact:true});
const region = (root,name)=>root.getByRole('region',{name,exact:true});
async function check(page,url,out,record,screen,original,token) {
  const api = url+'/api/tasks/'+record.task_id+'/test-changes';
  const issues = [], loads = [];
  let checks = 0, staleOnce = false, captured;
  await page.context().route('**/*',async route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      if (u.pathname.endsWith('/test-changes')) loads.push(req.url());
      // One opt-in demo replay deliberately receives an obsolete response. This
      // route is restricted to the exact loopback GET; do not touch the server.
      if (staleOnce && req.url()===api) {
        staleOnce = false;
        const real = await route.fetch({maxRedirects:0});
        captured = await real.json();
        return route.fulfill({json:{...captured,patch_sha256:'0'.repeat(64)}});
      }
      return route.continue();
    }
    issues.push([req.method(),u.pathname]);
    return route.abort('blockedbyclient');
  });
  page.on('pageerror',err=>issues.push(err.message));
  page.on('response',r=>{
    if (r.status()>=400 && !(token && r.status()===401 && r.url()===url+'/api/session')) {
      issues.push([new URL(r.url()).pathname,r.status()]);
    }
  });
  const trigger = button(page,'测试变更审查');
  const modal = page.getByRole('dialog',{name:'测试变更审查',exact:true});
  const summary = region(modal,'审查摘要');
  const fits = async (loc,label)=>{
    assert(await loc.evaluate(el=>{
      const r = el.getBoundingClientRect();
      return document.documentElement.scrollWidth<=innerWidth && r.left>=-1 &&
        r.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
    }),label+' overflow on '+screen);
  };
  const shot = async (label,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await fits(focus,label);
    const data = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(data.length<500000);
    fs.writeFileSync(path.join(out,'test-changes-'+label+'-'+screen+'.jpg'),data);
  };
  const compact = text=>text.replace(/\s/g,'');
  const key = entry=>entry.path+' '+entry.name;
  const inspect = async (control=trigger)=>{
    await control.waitFor();
    await fits(control,'trigger');
    assert.equal(loads.length,checks,'request before explicit click');
    const pending = page.waitForResponse(r=>r.url()===api);
    await control.click();
    const response = await pending;
    assert.equal(response.status(),200);
    assert.deepEqual(loads,Array(++checks).fill(api));
    assert.deepEqual(await response.json(),record);
    await summary.waitFor();
    await fits(modal,'dialog');
    const metrics = compact(await summary.innerText());
    const flagged = record.items.filter(item=>item.signals.length);
    for (const expected of ['需要关注'+flagged.length,'其他变更'+(record.items.length-flagged.length),'未解析0','省略0']) {
      assert(metrics.includes(expected),metrics);
    }
    const attention = region(modal,'需要关注'), other = region(modal,'其他变更');
    assert.equal(await attention.getByRole('article').count(),flagged.length);
    assert.equal(await other.getByRole('article').count(),record.items.length-flagged.length);
    const details = summary.locator('summary');
    await details.click();
    for (const hash of [record.revision,record.candidate_revision,record.patch_sha256]) {
      await summary.getByText(hash,{exact:true}).waitFor();
    }
    await details.click();
    if (!flagged.length) assert((await attention.innerText()).includes('未识别到风险信号'));
    for (const entry of record.items) {
      const parent = entry.signals.length?attention:other;
      const row = parent.getByRole('article',{name:key(entry),exact:true});
      await row.waitFor();
      await fits(row,entry.name);
      const text = await row.innerText();
      assert(text.includes(entry.name) && text.includes(entry.path),text);
      const locations = [entry.before,entry.after].map(loc=>
        loc?'L'+loc.start+(loc.start===loc.end?'':'–'+loc.end)+loc.assertions+'个断言':'无此定义');
      assert.deepEqual((await row.locator('.test-locations > div').allTextContents()).map(compact),
        ['基准'+locations[0],'提案'+locations[1]]);
      assert.equal(text.includes('新增恒真断言'),!!entry.signals.length);
      assert.equal(await button(row,'基准源码 '+key(entry)).count(),Number(!!entry.before));
      assert.equal(await button(row,'查看提案变更 '+key(entry)).count(),1);
    }
  };
  const diff = file=>page.locator('details.panel.diff').filter({has:page.getByText(file,{exact:true})});
  const collapse = async file=>{
    const box = diff(file);
    if (await box.evaluate(el=>el.open)) await box.locator('summary .file-path').click();
    assert(!await box.evaluate(el=>el.open));
  };
  const hash = new URLSearchParams({repo:record.repo_id,page:'task',task:record.task_id,tab:'diff'});
  await page.goto(url+'/#'+hash);
  if (token) {
    await page.getByLabel('访问密钥').fill(token);
    await button(page,'登录').click();
  }
  await trigger.waitFor();
  const item = record.items[0];
  await collapse(item.path);
  await inspect();
  await shot(token?'review':'demo',summary);
  if (token && screen==='mobile') {
    await summary.locator('summary').click();
    await shot('signal',region(modal,'需要关注'));
  }
  const before = page.url();
  await button(modal,'查看提案变更 '+key(item)).click();
  await modal.waitFor({state:'detached'});
  const box = diff(item.path);
  await box.locator('summary:focus').waitFor();
  assert(await box.evaluate(el=>el.open));
  assert.equal(page.url(),before);
  const lines = await box.locator('.row.add code').allTextContents();
  if (token) {
    assert(lines.some(line=>line.trim()==='self.assertTrue(True)'));
    assert(lines.some(line=>line.includes('def test_full_amount(')));
    await shot('focused',box);
    await inspect();
    await button(modal,'基准源码 '+key(item)).click();
    await modal.waitFor({state:'detached'});
    await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
    const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert.equal(params.get('repo'),record.repo_id);
    assert.equal(params.get('path'),item.path);
    assert.equal(params.get('start'),String(item.before.start));
    assert.equal(params.get('end'),String(item.before.end));
    const rows = page.locator('.source-row.highlighted');
    await rows.first().waitFor();
    assert.deepEqual(await rows.locator('code').allTextContents(),
      original.split('\n').slice(item.before.start-1,item.before.end));
    // Individual source lines deliberately scroll inside the source panel.
    // Check viewport containment at the panel boundary, not the code grid.
    await shot('source',page.locator('.panel.source'));
  } else {
    for (const change of record.items) {
      assert(lines.some(line=>line.includes('def '+change.name.split('.').at(-1)+'(')));
    }
    staleOnce = true;
    await trigger.press('Enter');
    const alert = modal.getByRole('alert');
    await alert.waitFor();
    assert.deepEqual(captured,record);
    assert.deepEqual(loads,Array(++checks).fill(api));
    assert.match(await alert.innerText(),/不一致/);
    assert.equal(await modal.getByRole('article').count(),0);
    await shot('stale',alert);
    await inspect(button(modal,'重试'));
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
  }
  assert.equal(loads.length,token?2:3);
  assert.deepEqual(issues,[]);
}

(async()=>{
  const [url,control,out] = process.argv.slice(2);
  for (const origin of [url,control]) assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {review,replay,token,original} = JSON.parse(fs.readFileSync(0,'utf8'));
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    for (const [screen,viewport] of [['desktop',{width:1280,height:940}],['mobile',{width:390,height:844}]]) {
      for (const [origin,record,key] of [[url,review,token],[control,replay,null]]) {
        const page = await browser.newPage({viewport,serviceWorkers:'block'});
        page.setDefaultTimeout(6500);
        try {
          await check(page,origin,out,record,screen,original,key);
          console.log(screen+': '+(key?'mock test regression, baseline and diff jumps':'4 demo additions, stale response rejection and retry')+' passed.');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
