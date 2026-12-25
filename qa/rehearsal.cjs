const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const [url,out] = process.argv.slice(2);
  const origin = new URL(url);
  assert.equal(origin.hostname,'127.0.0.1');
  assert.equal(origin.protocol,'http:');
  assert.equal(origin.origin,url);
  const {token,query,target,digest,order,lengths} = JSON.parse(fs.readFileSync(0,'utf8'));
  const desktop = {width:1280,height:820};
  const mobile = {width:390,height:844};
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({viewport:desktop,serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    const issues = [], posts = [], digests = new Set();
    let delayRehearsal;
    await page.context().route('**/*',async route=>{
      const req = route.request(), u = new URL(req.url());
      if (u.origin===url) {
        if (req.method()==='GET') return route.continue();
        if (req.method()==='POST' && /^\/api\/context\/(preview|rehearsal)$/.test(u.pathname)) {
          posts.push(u.pathname);
          if (delayRehearsal && u.pathname==='/api/context/rehearsal') {
            const gate = delayRehearsal;
            delayRehearsal = undefined;
            try {
              const response = await route.fetch({maxRedirects:0,timeout:6000});
              gate.resolve({route,response});
            } catch (err) {
              gate.reject(err);
            }
            return;
          }
          return route.continue();
        }
      }
      issues.push([u.pathname,req.method()]);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',res=>{
      if (res.status()>=400 && !(res.status()===401 && res.url()===url+'/api/session')) {
        issues.push([new URL(res.url()).pathname,res.status()]);
      }
    });
    const modal = page.getByRole('dialog');
    const button = name=>page.getByRole('button',{name,exact:true});
    const check = name=>modal.getByRole('checkbox',{name,exact:true});
    const region = name=>modal.getByRole('region',{name,exact:true});
    const prompt = modal.getByRole('textbox',{name:/任务描述/});
    const submit = button('提交远程任务');
    const preview = region('外发预览');
    const consent = check('同意远程外发');
    const rehearsal = region('编辑预算试算');
    const inspect = button('试算编辑预算');
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
      for (const loc of [modal,rehearsal,focus]) {
        assert(await loc.evaluate(el=>{
          const r = el.getBoundingClientRect();
          return document.documentElement.scrollWidth<=innerWidth && r.left>=-1 &&
            r.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
        }),'horizontal overflow in '+name);
      }
      const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'rehearsal-'+name+'.jpg'),bytes);
    };
    const post = async (endpoint,trigger,expected)=>{
      const api = url+'/api/context/'+endpoint;
      const done = page.waitForResponse(r=>r.request().method()==='POST' && r.url()===api);
      await trigger.click();
      const response = await done;
      assert.equal(response.status(),200,api);
      assert.deepEqual(response.request().postDataJSON(),expected);
      return response.json();
    };
    const invalidated = async ()=>{
      await preview.waitFor({state:'hidden'});
      for (const loc of [rehearsal,inspect,consent]) assert.equal(await loc.count(),0);
      assert(await submit.isDisabled());
    };

    const windows = region('文件窗口');
    const targets = region('点名覆盖');
    const baseline = button('检索顺序'), alternative = button('备选顺序');
    const compact = s=>s.replace(/[\s,]/g,'');
    const preflight = async body=>{
      const n = posts.length;
      const pre = await post('preview',button('预览外发内容'),body);
      assert(!digests.has(pre.digest));
      digests.add(pre.digest);
      assert.deepEqual(pre.pinned_paths,body.pinned_paths);
      await inspect.waitFor();
      assert.equal(posts.length,n+1,'rehearsal must be opt-in');
      assert.equal(await rehearsal.count(),0);
      assert(!await consent.isChecked());
      assert(await submit.isDisabled());
      return {...body,context_digest:pre.digest};
    };
    const verify = async (plan,paths,chosen,ends,pinned=false)=>{
      const complete = paths.indexOf(target)<2;
      assert.equal(plan.characters,26000);
      assert.deepEqual(plan.targets,[{
        mention:'final_guard',path:target,planning:'partial',editing:complete?'full':'partial',
      }]);
      const label = compact(await targets.innerText());
      assert(label.includes('final_guard') && label.includes(target),label);
      assert(label.includes('规划部分覆盖'),label);
      assert(label.includes(complete?'编辑完整覆盖':'编辑部分覆盖'),label);
      const rows = windows.getByRole('listitem');
      assert.equal(await rows.count(),3);
      assert.deepEqual(plan.rows,paths.map((file,i)=>({
        path:file,pinned:pinned && i===0,source:lengths[file],chosen:chosen[i],
        start:1,end:ends[i],state:i===2?'trimmed':'whole',
      })));
      for (const [i,row] of plan.rows.entries()) {
        const text = compact(await rows.nth(i).innerText());
        for (const token of [row.path,row.chosen+'/'+row.source,'L1–'+row.end,
              row.state==='whole'?'全文':'总预算裁剪']) assert(text.includes(token),text);
        assert.equal(text.includes('已固定'),row.pinned);
      }
      assert.equal(await rehearsal.getByRole('progressbar').getAttribute('value'),'26000');
      assert(await consent.isChecked() && await submit.isEnabled());
    };
    const startDelayed = async ()=>{
      const held = new Promise((resolve,reject)=>{delayRehearsal={resolve,reject};});
      await inspect.click();
      const {route,response} = await held;
      assert.equal(response.status(),200);
      return {route,response};
    };

    await page.goto(url);
    await page.getByLabel('访问密钥').fill(token);
    await button('登录').click();
    await button('新建任务').first().click();
    await prompt.fill(query.prompt);
    const initial = await preflight(query);
    assert.equal(initial.context_digest,digest);
    await consent.check();

    // Tamper exactly one loopback response; retry must restore the real report.
    const stale = await startDelayed();
    const actual = await stale.response.json();
    assert.equal(actual.digest,digest);
    await stale.route.fulfill({json:{...actual,digest:'0'.repeat(64)}});
    await modal.getByRole('alert').filter({hasText:'试算结果与当前预览不一致'}).waitFor();
    assert.equal(await rehearsal.count(),0);
    const result = await post('rehearsal',button('重新试算'),initial);
    assert.deepEqual(result,actual);
    assert.deepEqual([result.permutations,result.unresolved,result.omitted],[6,0,0]);
    await rehearsal.getByText('试算 6 种排列').waitFor();
    const [first,second] = order;
    assert.equal(await baseline.getAttribute('aria-pressed'),'true');
    assert.match(await baseline.innerText(),/完整覆盖\s*0\/1/);
    assert.match(await alternative.innerText(),/完整覆盖\s*1\/1/);
    const verifyBaseline = ()=>verify(result.baseline,order,[10919,10919,4162],[157,157,61]);
    const verifyOther = ()=>verify(result.alternative,[first,target,second],[10919,7397,7684],[157,107,111]);
    for (const [screen,viewport] of [['desktop',desktop],['mobile',mobile]]) {
      await page.setViewportSize(viewport);
      await baseline.click();
      await verifyBaseline();
      await shot('baseline-'+screen,targets);
      await alternative.click();
      assert.equal(await alternative.getAttribute('aria-pressed'),'true');
      await verifyOther();
      await shot('alternative-'+screen,targets);
      if (screen==='mobile') await shot('windows-mobile',windows);
    }
    assert.equal(posts.length,3,'switching plans must stay local');
    await button('固定试算文件 '+target).click();
    await invalidated();
    const pinned = await preflight({...query,pinned_paths:[target]});
    await consent.check();
    const report = await post('rehearsal',inspect,pinned);
    assert.equal(report.digest,pinned.context_digest);
    assert.equal(report.permutations,2);
    assert.equal(report.alternative,null);
    await rehearsal.getByText('试算 2 种排列').waitFor();
    assert.equal(await alternative.count(),0);
    await verify(report.baseline,[target,first,second],[7397,10919,7684],[107,157,111],true);
    await shot('pinned-mobile',windows);

    // Close and reopen, leaving the real response in flight. Editing the
    // prompt must cancel the request and not restore stale consent on arrival.
    await inspect.click();
    await rehearsal.waitFor({state:'detached'});
    const late = await startDelayed();
    assert.deepEqual(await late.response.json(),report);
    const settled = page.waitForEvent('requestfailed',{predicate:r=>r===late.route.request()});
    const changed = query.prompt+' 另外复核跨境订单。';
    await prompt.fill(changed);
    await invalidated();
    await preflight({...query,prompt:changed,pinned_paths:[target]});
    await late.route.fulfill({response:late.response});
    await settled;
    assert.equal(await rehearsal.count(),0);
    assert(!await consent.isChecked());
    assert(await submit.isDisabled());
    assert.deepEqual(posts.map(p=>p.split('/').at(-1)),[
      'preview','rehearsal','rehearsal','preview','rehearsal','rehearsal','preview',
    ]);
    assert.deepEqual(issues,[]);
    console.log('Chrome: 1280/390; 6 permutations, 26000 characters; target 4162 -> 7397/7397, pins, retry and late cancellation passed.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
