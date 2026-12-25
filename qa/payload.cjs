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
  const {token,cases} = JSON.parse(fs.readFileSync(0,'utf8'));
  const desktop = {width:1280,height:820};
  const mobile = {width:390,height:844};
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const visit = async ({name,query,digest,baseline,alternatives,order})=>{
      const page = await browser.newPage({viewport:desktop,serviceWorkers:'block'});
      page.setDefaultTimeout(7000);
      const issues = [], posts = [];
      let mismatch = name==='quotes';
      await page.context().route('**/*',async route=>{
        const req = route.request(), u = new URL(req.url());
        if (u.origin===url) {
          if (req.method()==='GET') return route.continue();
          if (req.method()==='POST' && /^\/api\/context\/(preview|rehearsal)$/.test(u.pathname)) {
            posts.push(u.pathname);
            if (mismatch && u.pathname==='/api/context/rehearsal') {
              mismatch = false;
              // An over-budget payload incorrectly labeled "fits" must not render.
              const response = await route.fetch({maxRedirects:0,timeout:6000});
              const data = await response.json();
              assert.deepEqual(data.baseline.payload,baseline);
              data.baseline.payload.state = 'fits';
              return route.fulfill({json:data});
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
        fs.writeFileSync(path.join(out,'payload-'+name+'.jpg'),bytes);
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

      const labels = {fits:'预算内',depends:'取决于计划',over:'必定超限'};
      const display = region('业务 JSON 预算');
      const selected = button('检索顺序'), other = button('备选顺序');
      const format = n=>n.toLocaleString('zh-CN');
      const verify = async (plan,expected,control)=>{
        assert.equal(plan.characters,26000);
        assert.deepEqual(plan.payload,expected);
        assert.equal(await control.getAttribute('aria-pressed'),'true');
        assert((await control.innerText()).includes(labels[expected.state]));
        assert.equal(await rehearsal.getByRole('progressbar').getAttribute('value'),'26000');
        const text = (await display.innerText()).replace(/\s+/g,'');
        const {state,limit,source_json,edit_min,edit_max,repair_extra_max} = expected;
        const delta = {fits:['至少剩余',limit-edit_max],depends:['最多超出',edit_max-limit],
          over:['至少超出',edit_min-limit]}[state];
        for (const fragment of [
          '业务JSON·'+labels[state],delta[0]+format(delta[1])+'字符',
          '首次编辑'+format(edit_min)+'–'+format(edit_max)+'/'+format(limit)+'字符',
          '源码JSON'+format(source_json)+'字符','修正最多另增'+format(repair_extra_max)+'字符',
        ]) assert(text.includes(fragment),fragment+' not found in '+text);
        // Advisory only. Rehearsal is not authorization, and viewing another order
        // may neither change the submitted scope nor create a task.
        assert(!await consent.isChecked() && await submit.isDisabled());
      };
      const route = new URLSearchParams({repo:query.repo_id,page:'tasks'});
      await page.goto(url+'/#'+route);
      await page.getByLabel('访问密钥').fill(token);
      await button('登录').click();
      await button('新建任务').first().click();
      await prompt.fill(query.prompt);
      if (query.pinned_paths) {
        const scope = button('调整外发范围');
        await scope.click();
        for (const file of query.pinned_paths) {
          const pin = button('固定文件 '+file);
          await pin.click();
          assert.equal(await pin.getAttribute('aria-pressed'),'true');
        }
        await scope.click();
      }
      const pre = await post('preview',button('预览外发内容'),query);
      assert.equal(pre.digest,digest);
      await preview.waitFor();
      assert.deepEqual(posts,['/api/context/preview']);
      assert.equal(await display.count(),0);
      const body = {...query,context_digest:digest};
      if (mismatch) {
        const broken = await post('rehearsal',inspect,body);
        assert.equal(broken.baseline.payload.state,'fits');
        await modal.getByRole('alert').filter({hasText:'试算结果与当前预览不一致'}).waitFor();
        assert.equal(await display.count(),0);
        assert.equal(await rehearsal.count(),0);
      }
      const report = await post('rehearsal',name==='quotes'?button('重新试算'):inspect,body);
      assert.equal(report.digest,digest);
      assert.deepEqual(report.baseline.rows.map(r=>r.path),order);
      assert.deepEqual(report.baseline.rows.filter(r=>r.pinned).map(r=>r.path),query.pinned_paths||[]);
      assert.equal(report.permutations,name==='rescue'?24:1);
      await display.waitFor();
      let recovered;
      if (name==='rescue') {
        const paths = report.alternative.rows.map(r=>r.path);
        recovered = alternatives[paths.join(',')];
        assert.equal(recovered.state,'fits');
        assert.equal(baseline.state,'over');
      } else {
        assert.equal(report.alternative,null);
        assert.equal(await other.count(),0);
      }
      for (const [screen,viewport] of [['desktop',desktop],['mobile',mobile]]) {
        await page.setViewportSize(viewport);
        await selected.click();
        await verify(report.baseline,baseline,selected);
        await shot(name+'-'+screen,display);
        if (recovered) {
          await other.click();
          await verify(report.alternative,recovered,other);
          await shot('optimized-'+screen,display);
        }
      }
      assert.deepEqual(posts,['/api/context/preview',
        ...Array(name==='quotes'?2:1).fill('/api/context/rehearsal')]);
      assert.deepEqual(issues,[]);
      console.log(name,'26000 chars, sources',baseline.source_json,'edit',baseline.edit_min,
        baseline.edit_max,baseline.state,recovered?'-> '+recovered.state:'','desktop/mobile passed');
      await page.close();
    };
    for (const item of cases) await visit(item);
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
