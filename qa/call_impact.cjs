// Reviewer view: proposal data must be requested explicitly and remain read-only.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const button = (root,name)=>root.getByRole('button',{name,exact:true});
const region = (root,name)=>root.getByRole('region',{name,exact:true});
async function check(page,url,out,record,screen,original,token) {
  const api = url+'/api/tasks/'+record.task_id+'/call-impact';
  const issues = [], loads = [];
  let checks = 0, tamperOnce = false, captured;
  await page.context().route('**/*',async route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      if (u.pathname.endsWith('/call-impact')) loads.push(req.url());
      // Inject a bad baseline line or an obsolete patch hash exactly once.
      // Only alter the response to this exact loopback GET, not the server.
      if (tamperOnce && req.url()===api) {
        tamperOnce = false;
        const real = await route.fetch({maxRedirects:0});
        captured = await real.json();
        const broken = structuredClone(captured);
        if (token) broken.items[0].calls[0].line = 99999;
        else broken.patch_sha256 = '0'.repeat(64);
        return route.fulfill({json:broken});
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
  const trigger = button(page,'调用兼容性');
  const modal = page.getByRole('dialog',{name:'调用兼容性',exact:true});
  const summary = region(modal,'调用摘要');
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
    fs.writeFileSync(path.join(out,'call-impact-'+label+'-'+screen+'.jpg'),data);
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
    const riskCount = record.items.flatMap(item=>item.calls).length;
    for (const expected of ['风险调用'+riskCount,'待确认0','兼容0','签名变更'+record.items.length]) {
      assert(metrics.includes(expected),metrics);
    }
    assert.equal(await modal.getByRole('article').count(),record.items.length);
    const details = summary.locator('summary');
    await details.click();
    for (const hash of [record.revision,record.candidate_revision,record.patch_sha256]) {
      await summary.getByText(hash,{exact:true}).waitFor();
    }
    await details.click();
    if (!record.items.length) {
      assert((await modal.innerText()).includes('未发现公开顶层函数的签名变更'));
      assert.equal(await modal.getByRole('button',{name:/^基准(定义|调用) /}).count(),0);
    }
    for (const item of record.items) {
      const panel = modal.getByRole('article',{name:key(item),exact:true});
      await panel.waitFor();
      await fits(panel,item.name);
      const text = await panel.innerText();
      for (const value of [item.path,item.before.signature,item.after.signature]) {
        assert(text.includes(value),text);
      }
      assert.equal(await button(panel,'基准定义 '+item.path+' L'+item.before.line).count(),1);
      assert.equal(await button(panel,'查看提案变更 '+key(item)).count(),1);
      assert.deepEqual(await panel.locator('.call-signatures code').allTextContents(),
        [item.before.signature,item.after.signature]);
      const rows = panel.getByRole('list',{name:'基准调用点'}).getByRole('listitem');
      assert.equal(await rows.count(),item.calls.length);
      for (const call of item.calls) {
        const row = rows.filter({has:button(page,'基准调用 '+call.path+' L'+call.line)});
        await row.waitFor();
        await fits(row,call.path);
        const label = await row.innerText();
        assert(label.includes('不兼容') && label.includes(call.path+':'+call.line),label);
        assert(!label.includes('文件有变更'));
      }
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
  if (item) await collapse(item.path);
  await inspect();
  await shot(token?'review':'demo',summary);
  if (token) {
    if (screen==='mobile') await shot('callers',modal.getByRole('article'));
    const before = page.url();
    await button(modal,'查看提案变更 '+key(item)).click();
    await modal.waitFor({state:'detached'});
    const box = diff(item.path);
    await box.locator('summary:focus').waitFor();
    assert(await box.evaluate(el=>el.open));
    assert.equal(page.url(),before);
    const lines = await box.locator('.row.add code').allTextContents();
    assert(lines.some(line=>line.trim()==='def quote(*, order: Order) -> Quote:'));
    await shot('focused',box);

    // A diagnostic must navigate to the baseline call, never a proposal line.
    for (const [index,target] of [{path:item.path,line:item.before.line}, ...item.calls].entries()) {
      await inspect();
      await button(modal,(index?'基准调用 ':'基准定义 ')+target.path+' L'+target.line).click();
      await modal.waitFor({state:'detached'});
      await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
      const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
      assert.equal(params.get('repo'),record.repo_id);
      assert.equal(params.get('path'),target.path);
      assert.equal(params.get('start'),String(target.line));
      assert.equal(params.get('end'),String(target.line));
      const highlighted = page.locator('.source-row.highlighted code');
      await highlighted.first().waitFor();
      assert.deepEqual(await highlighted.allTextContents(),[original[target.path].split('\n')[target.line-1]]);
      await shot(['definition','checkout','test'][index],page.locator('.panel.source'));
      await page.goBack();
      await trigger.waitFor();
      assert.equal(page.url(),before);
    }
  } else {
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
  }
  tamperOnce = true;
  await trigger.press('Enter');
  const alert = modal.getByRole('alert');
  await alert.waitFor();
  assert.deepEqual(captured,record);
  assert.deepEqual(loads,Array(++checks).fill(api));
  assert.match(await alert.innerText(),/不一致/);
  assert.equal(await modal.getByRole('article').count(),0);
  if (!token) await shot('stale',alert);
  await inspect(button(modal,'重试'));
  await page.keyboard.press('Escape');
  await modal.waitFor({state:'detached'});
  assert.equal(loads.length,token?6:3);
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
          console.log(screen+': '+(key?'keyword-only proposal, two incompatible callers, definition and diff jumps, invalid call rejected and retried':'empty demo, stale response rejection and retry')+' passed.');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
