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
  const {token,query,target,archive,hidden,method,digest,lines} = JSON.parse(fs.readFileSync(0,'utf8'));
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
    let delayCoverage;
    await page.context().route('**/*',async route=>{
      const req = route.request(), u = new URL(req.url());
      if (u.origin===url) {
        if (req.method()==='GET') return route.continue();
        if (req.method()==='POST' && /^\/api\/context\/(preview|coverage)$/.test(u.pathname)) {
          posts.push(u.pathname);
          if (delayCoverage && u.pathname==='/api/context/coverage') {
            const gate = delayCoverage;
            delayCoverage = undefined;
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
    const scope = button('调整外发范围');
    const preview = region('外发预览');
    const consent = check('同意远程外发');
    const coverage = region('上下文盲点');
    const inspect = button('检查上下文盲点');
    const article = name=>coverage.getByRole('article',{name:'点名 '+name,exact:true});
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
      for (const loc of [modal,coverage,focus]) {
        assert(await loc.evaluate(el=>{
          const r = el.getBoundingClientRect();
          return document.documentElement.scrollWidth<=innerWidth && r.left>=-1 &&
            r.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
        }),'horizontal overflow in '+name);
      }
      const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'coverage-'+name+'.jpg'),bytes);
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
      for (const loc of [coverage,inspect,consent]) assert.equal(await loc.count(),0);
      assert(await submit.isDisabled());
    };
    const pin = async (mention,file)=>{
      await article(mention).getByRole('button',{name:'固定候选文件 '+file,exact:true}).click();
      await invalidated();
      await modal.getByText(/已固定候选文件，请重新预览/).waitFor();
    };
    const exclude = async file=>{
      await scope.click();
      await check('排除文件 '+file).check();
      await scope.click();
      await invalidated();
    };
    const report = async body=>{
      const n = posts.length;
      const pre = await post('preview',button('预览外发内容'),body);
      assert.deepEqual(pre.pinned_paths,body.pinned_paths);
      assert.deepEqual(pre.excluded_paths,body.excluded_paths);
      assert(!digests.has(pre.digest));
      if (!n) assert.equal(pre.digest,digest);
      digests.add(pre.digest);
      await preview.waitFor();
      assert.equal(await consent.isChecked(),false);
      assert(await submit.isDisabled());
      await consent.check();
      assert(await submit.isEnabled());
      assert.equal(await coverage.count(),0);
      assert.equal(posts.length,n+1,'check must be opt-in');
      const data = await post('coverage',inspect,{...body,context_digest:pre.digest});
      assert.equal(data.digest,pre.digest);
      assert(!JSON.stringify(data).includes('SYNTHETIC_PRIVATE_MARKER'));
      await coverage.waitFor();
      assert.equal(await coverage.getByRole('article').count(),data.items.length);
      assert(await consent.isChecked());
      return data;
    };
    const verify = async (pins=[],excluded=[hidden])=>{
      const body = {...query,excluded_paths:excluded,...(pins.length && {pinned_paths:pins})};
      const data = await report(body);
      const ambiguous = !excluded.includes(archive);
      const paths = ambiguous?[archive,target]:[target];
      const targets = {
        [target]:[target],[method]:[target],'policy.py':paths,normalize_amount:paths,
        'shop/pricing.py':['shop/pricing.py'],[hidden]:[],HiddenAudit:[],unknown_rule:[],
      };
      assert.equal(data.omitted,0);
      assert.deepEqual(data.items.map(i=>i.mention),Object.keys(targets));
      const states = ['允许范围内未找到','唯一匹配','存在歧义'];
      for (const item of data.items) {
        const name = item.mention;
        const files = targets[name];
        const node = article(name);
        const text = await node.innerText();
        assert.equal(item.kind,name.endsWith('.py')?'path':'symbol');
        assert.equal(item.state,['missing','unique','ambiguous'][files.length]);
        assert.equal(item.total,files.length);
        assert(text.includes(states[files.length]),name+': '+text);
        assert.deepEqual(item.candidates.map(c=>c.path),files);
        for (const c of item.candidates) {
          const pinned = pins.includes(c.path);
          assert.equal(c.pinned,pinned);
          assert.equal(c.reserved,pinned?'full':'none');
          assert.equal(c.can_pin,!pinned && pins.length<2);
          assert(text.includes(c.path));
          if (pinned) assert(text.includes('已固定'));
          if (!c.can_pin && !pinned) assert(text.includes('固定已达上限'));
          if (name===method || name===target) {
            assert.deepEqual([c.start,c.end],name===method?[2,104]:[1,lines]);
            assert.equal(c.symbol,name===method?method:null);
            assert.equal(c.planning,'partial');
            assert.match(text,/规划片段\s*部分覆盖/);
            assert.match(text,pinned?/固定窗口\s*完整覆盖/:/固定窗口\s*未覆盖/);
          }
        }
      }
      if (!ambiguous) assert(!(await coverage.innerText()).includes(archive));
    };

    await page.goto(url);
    await page.getByLabel('访问密钥').fill(token);
    await button('登录').click();
    await button('新建任务').first().click();
    await prompt.fill(query.prompt);
    await exclude(hidden);
    await verify();
    await shot('desktop',article(target));
    await shot('ambiguous-desktop',article('policy.py'));

    // Coverage is advisory. Only a change of scope should clear prior consent.
    await pin(method,target);
    await page.setViewportSize(mobile);
    await verify([target]);
    await shot('pinned-mobile',article(method));
    await pin('policy.py',archive);
    await verify([archive,target]);
    assert.equal(await coverage.getByRole('button',{name:/^固定候选文件/}).count(),0);

    // Excluding one pinned candidate removes its pin and disambiguates both mentions.
    await exclude(archive);
    await verify([target],[archive,hidden]);
    await shot('unique-mobile',article('policy.py'));
    await shot('missing-mobile',article('HiddenAudit'));

    // Editing the prompt must also invalidate stale coverage. Repeated mentions count once.
    const names = Array.from({length:18},(_,i)=>'extra_rule_'+i);
    const expanded = '逐个检查：'+[...names,names[0]].map(x=>'`'+x+'`').join('、');
    await prompt.fill(expanded);
    await invalidated();
    const cap = await report({...query,prompt:expanded,pinned_paths:[target],excluded_paths:[archive,hidden]});
    assert.equal(cap.omitted,2);
    assert.deepEqual(cap.items.map(i=>i.mention),names.slice(0,16));
    await coverage.getByText(/另有 2 项未展示/).waitFor();
    // Hold an actual API response until a new preview has replaced its scope.
    const held = new Promise((resolve,reject)=>{delayCoverage = {resolve,reject};});
    await inspect.click();
    const {route,response} = await held;
    assert.equal(response.status(),200);
    assert.deepEqual(await response.json(),cap);
    const changed = '重新检查 `shop/pricing.py` 的整数金额规则。';
    const settled = page.waitForEvent('requestfailed',{
      predicate:req=>req===route.request(),timeout:6000,
    });
    await prompt.fill(changed);
    await invalidated();
    const next = await post('preview',button('预览外发内容'),{
      ...query,prompt:changed,pinned_paths:[target],excluded_paths:[archive,hidden],
    });
    assert.notEqual(next.digest,cap.digest);
    await inspect.waitFor();
    await route.fulfill({response});
    await settled;
    assert.equal(await coverage.count(),0);
    assert.equal(await consent.isChecked(),false);
    assert(await submit.isDisabled());
    assert(await inspect.isEnabled());
    const expected = Array.from({length:5},()=>['/api/context/preview','/api/context/coverage']).flat();
    assert.deepEqual(posts,[...expected,'/api/context/coverage','/api/context/preview']);
    assert.deepEqual(issues,[]);
    console.log('Chrome: desktop + mobile; 6 opt-in checks including late cancellation; multi-chunk method, ambiguity, exclusions, pins, consent, stale results and cap passed.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
