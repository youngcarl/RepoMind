// Only loopback GETs, two explicit previews, a trial and one independent task per owner.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

async function run(page,url,out,data,screen,kind) {
  const row = data.rows[kind==='peer'?'edit':kind];
  const negative = kind==='legacy' || kind==='peer';
  const previewAPI = '/api/context/preview', trialAPI = '/api/context/rehearsal';
  const allowed = negative?[]:[previewAPI,previewAPI,trialAPI,'/api/tasks'];
  const writes = [], issues = [];
  let permit;
  await page.context().route('**/*',route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url) {
      if (req.method()==='GET') return route.continue();
      if (req.method()==='POST' && req.url()===url+allowed[writes.length] && permit) {
        const body = req.postDataJSON();
        try {
          assert.deepEqual(body,permit);
          if (u.pathname==='/api/tasks') assert(req.headers()['idempotency-key']);
          permit = null;
          writes.push(u.pathname);
          return route.continue();
        } catch (e) {
          console.error(e.message);
        }
      }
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
  const exact = name=>({name,exact:true});
  const entry = page.getByRole('button',exact('调整范围新建'));
  const modal = page.getByRole('dialog',exact('调整范围新建'));
  const action = name=>modal.getByRole('button',exact(name));
  const check = name=>modal.getByRole('checkbox',exact(name));
  const description = modal.getByRole('textbox',{name:/任务描述/});
  const scope = action('调整外发范围');
  const prepare = action('预览外发内容');
  const submit = action('提交远程任务');
  const consent = check('同意远程外发');
  const preview = modal.getByRole('region',exact('外发预览'));
  const pin = file=>action('固定文件 '+file);
  const exclude = file=>check('排除文件 '+file);
  const post = async (endpoint,body,control,status=200)=>{
    permit = body;
    const pending = page.waitForResponse(r=>r.request().method()==='POST' && r.url()===url+endpoint);
    await control.focus();
    assert(await control.evaluate(el=>el===document.activeElement));
    await page.keyboard.press('Enter');
    const response = await pending;
    assert.equal(response.status(),status);
    assert.equal(permit,null);
    return response.json();
  };
  const shot = async (label,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    for (const node of [focus,modal]) {
      assert(await node.evaluate(el=>{
        const box = el.getBoundingClientRect();
        return document.documentElement.scrollWidth<=innerWidth && box.left>=-1 &&
          box.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
      }),label+' overflow');
    }
    const jpeg = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(jpeg.length<500000);
    fs.writeFileSync(path.join(out,'rescope-'+label+'-'+screen+'.jpg'),jpeg);
  };
  const hash = new URLSearchParams({page:'task',repo:row.repo,task:row.id,tab:'events'});
  await page.goto(url+'/#'+hash);
  await page.getByLabel('访问密钥').fill(kind==='peer'?data.peer:data.token);
  await page.getByRole('button',exact('登录')).click();
  const diagnosis = page.getByRole('region',exact('任务诊断'));
  await diagnosis.getByText('context_budget',{exact:true}).waitFor();
  await page.locator('.timeline').waitFor();
  if (negative) {
    assert.equal(await entry.count(),0);
    assert.deepEqual(issues,[]);
    console.log(kind,'has no rescope button');
    return;
  }
  // Only focus the trigger once. A subsequent Enter must work without the
  // harness repairing lost focus after either the loading or editor dialog.
  const afterPaint = ()=>page.evaluate(()=>new Promise(done=>{
    requestAnimationFrame(()=>requestAnimationFrame(()=>done()));
  }));
  await entry.focus();
  for (const exit of ['Escape','取消','关闭']) {
    await page.keyboard.press('Enter');
    await description.waitFor();
    assert(await modal.evaluate(d=>d.contains(document.activeElement)),screen+' focus outside dialog');
    assert(await prepare.isDisabled() && await submit.isDisabled());
    if (exit==='Escape') await page.keyboard.press('Escape');
    else await action(exit).press('Enter');
    await modal.waitFor({state:'detached'});
    await afterPaint();
    assert(await entry.evaluate(el=>el===document.activeElement),
      screen+' focus not returned to rescope trigger after '+exit);
    assert.deepEqual(writes,[]);
    assert.deepEqual(issues,[]);
  }
  console.log(screen,'keyboard reopen and focus return after Escape, cancel and close passed');
  await entry.click();
  await description.waitFor();
  assert.equal(await description.inputValue(),data.prompt);
  assert(await prepare.isDisabled() && await submit.isDisabled());
  assert.equal(await consent.count(),0);
  await description.focus();
  await page.keyboard.press('Control+Enter');
  await afterPaint();
  assert.deepEqual(writes,[]);
  assert.deepEqual(issues,[]);
  await description.fill(data.prompt);
  assert(await prepare.isDisabled() && await submit.isDisabled());
  await shot('draft',description);
  await description.fill('  '+data.prompt+'  ');
  assert(await prepare.isDisabled());
  await description.fill(data.prompt);
  const [removed,kept] = data.pins;
  if (!await pin(removed).isVisible()) await scope.press('Enter');
  for (const file of data.pins) assert.equal(await pin(file).getAttribute('aria-pressed'),'true');
  assert(await exclude(data.excluded[0]).isChecked());
  await shot('scope',pin(kept));
  await exclude(removed).press('Space');
  assert.equal(await pin(removed).getAttribute('aria-pressed'),'false');
  assert.equal(await pin(kept).getAttribute('aria-pressed'),'true');
  await scope.press('Enter');
  assert(await prepare.isEnabled());
  const request = prompt=>({repo_id:row.repo,prompt,excluded_paths:data.nextExcluded,pinned_paths:data.nextPins});
  const preflight = async prompt=>{
    const view = await post(previewAPI,request(prompt),prepare);
    assert.notEqual(view.digest,row.digest);
    assert.deepEqual(view.pinned_paths,data.nextPins);
    assert.deepEqual(view.excluded_paths,data.nextExcluded);
    assert(!JSON.stringify(view).includes(data.secret));
    assert(!view.inventory.includes(removed) && !view.evidence.some(ref=>ref.path===removed));
    await preview.waitFor();
    assert(!await consent.isChecked() && await submit.isDisabled());
    return view.digest;
  };
  const first = await preflight(data.prompt);
  await consent.press('Space');
  assert(await submit.isEnabled());
  await description.fill(data.changed);
  await preview.waitFor({state:'hidden'});
  assert.equal(await consent.count(),0);
  assert(await submit.isDisabled());
  const second = await preflight(data.changed);
  assert.notEqual(second,first);
  const narrowed = {...request(data.changed),context_digest:second};
  const report = await post(trialAPI,narrowed,action('试算编辑预算'));
  assert.equal(report.digest,second);
  assert.equal(report.baseline.payload.state,'fits');
  const budget = modal.getByRole('region',exact('业务 JSON 预算'));
  await budget.waitFor();
  assert((await budget.innerText()).includes('预算内'));
  assert(!await consent.isChecked() && await submit.isDisabled());
  await shot('budget',budget);
  await consent.press('Space');
  assert(await submit.isEnabled());
  // Revocation must immediately disable submission; re-confirm by keyboard.
  await page.keyboard.press('Space');
  assert(!await consent.isChecked() && await submit.isDisabled());
  await page.keyboard.press('Space');
  assert(await consent.isChecked() && await submit.isEnabled());
  const fresh = await post('/api/tasks',{...narrowed,mode:'remote',confirm_remote:true},submit,202);
  assert.notEqual(fresh.id,row.id);
  assert.equal(fresh.context_digest,second);
  assert.equal(fresh.status,'queued');
  assert(!fresh.retry_of && !fresh.revision_of);
  await modal.waitFor({state:'detached'});
  await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('task')===fresh.id);
  assert.deepEqual(writes,allowed);
  assert.deepEqual(issues,[]);
  console.log(screen,kind,'preview changed twice; budget fits; independent queued task.');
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
    for (const kind of ['edit','repair','legacy','peer']) {
      const mobile = kind==='repair' || kind==='peer';
      const viewport = mobile?{width:390,height:844}:{width:1280,height:900};
      const page = await browser.newPage({viewport,serviceWorkers:'block'});
      page.setDefaultTimeout(5500);
      try {
        await run(page,url,out,data,mobile?'mobile':'desktop',kind);
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
