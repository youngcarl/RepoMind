// Real approved demo + uploaded synthetic targets. Only trial POSTs may leave the page.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {task,base,offset,binding,targets,expectedDiff} = JSON.parse(fs.readFileSync(0,'utf8'));
  const endpoint = url+'/api/tasks/'+task+'/transplant/preview';
  const labels = {
    ready:'可试应用', already_applied:'已应用', conflict:'存在冲突', blocked:'未通过检查',
  };
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({serviceWorkers:'block'});
    page.setDefaultTimeout(6800);
    const issues = [], posts = [], expectedPosts = [];
    await page.context().route('**/*',route=>{
      const request = route.request();
      const address = new URL(request.url());
      if (address.origin===url) {
        if (request.method()==='GET') return route.continue();
        if (request.method()==='POST' && request.url()===endpoint) {
          posts.push(request.postDataJSON());
          return route.continue();
        }
      }
      issues.push(['blocked',request.method(),address.pathname]);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('download',()=>issues.push('Unexpected download'));
    page.on('response',r=>{
      if (r.status()>=400) issues.push([new URL(r.url()).pathname,r.status()]);
    });
    const title = '跨快照试应用';
    const open = page.getByRole('button',{name:title,exact:true});
    const modal = page.getByRole('dialog',{name:title,exact:true});
    const picker = modal.getByRole('combobox',{name:'目标快照',exact:true});
    const run = modal.getByRole('button',{name:'开始试算',exact:true});
    const region = name=>modal.getByRole('region',{name,exact:true});
    const result = region('试应用结果');
    const diff = region('预览差异');
    const checks = region('静态检查');
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.evaluate(el=>el.scrollIntoView({block:'start',behavior:'instant'}));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
      for (const element of [modal,focus]) {
        assert(await element.evaluate(el=>{
          const r = el.getBoundingClientRect();
          return r.left>=-1 && r.right<=innerWidth+1 && r.top<innerHeight && r.bottom>0 &&
            el.scrollWidth<=el.clientWidth+1;
        }),'clipped trial content: '+name);
      }
      const bytes = await page.screenshot({type:'jpeg',quality:81,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'transplant-'+name+'.jpg'),bytes);
    };

    const preview = async (status,screen)=>{
      const target = targets[status];
      await picker.selectOption(target.target_id);
      // A previous target's diff and status must disappear before a new POST.
      await result.waitFor({state:'detached'});
      assert.equal(await diff.count(),0);
      assert.equal(await checks.count(),0);
      const full = modal.getByText('完整版本',{exact:true});
      await full.click();
      for (const revision of [binding.base_revision,target.target_revision,binding.patch_sha256]) {
        await modal.getByText(revision,{exact:true}).waitFor();
      }
      if (status==='ready') await shot('binding-'+screen,modal.locator('details[open]'));
      await full.click();
      assert.deepEqual(posts,expectedPosts);
      const input = {...binding,...target};
      expectedPosts.push(input);
      const pending = page.waitForResponse(r=>r.url()===endpoint && r.request().method()==='POST');
      await run.click();
      const response = await pending;
      assert.equal(response.status(),200);
      assert.deepEqual(response.request().postDataJSON(),input);
      const data = await response.json();
      assert.equal(data.status,status);
      for (const key of Object.keys(input)) assert.equal(data[key],input[key],key);
      const verdict = result.getByRole('status');
      await verdict.waitFor();
      assert.equal((await verdict.innerText()).trim(),labels[status]);
      const hunks = data.files.flatMap(file=>file.hunks);
      assert.equal(hunks.length,3);
      const locations = await region('区块定位').innerText();
      assert(locations.includes('shop/pricing.py') && locations.includes('tests/test_checkout.py'));
      if (status==='ready') {
        assert.equal(data.diff,expectedDiff);
        assert.equal(data.result_revision,targets.already_applied.target_revision);
        await result.getByText(data.result_revision,{exact:true}).waitFor();
        for (const h of hunks) {
          assert.equal(h.status,'relocated');
          assert.equal(h.target_line,h.base_line+offset);
          assert(locations.includes('目标 L'+h.target_line));
        }
        assert.deepEqual(data.checks.map(c=>c.status),['passed','passed','passed','skipped']);
        await checks.getByText('已跳过',{exact:true}).waitFor();
        await diff.locator('.row.add code').filter({hasText:'DISCOUNT_CENTS = 2_000'}).waitFor();
        await diff.locator('.row.add code').filter({hasText:'test_discount_applies_only_once'}).waitFor();
        await diff.locator('.row.remove code').filter({hasText:'return 0'}).waitFor();
        await shot('ready-'+screen,result);
        await shot('diff-'+screen,diff);
      } else {
        assert.equal(data.result_revision,null);
        assert.equal(data.diff,'');
        assert.equal(await diff.count(),0);
        if (status==='conflict') {
          assert(hunks.some(h=>h.status==='changed' && h.target_line===null));
          assert(locations.includes('目标未定位') && locations.includes('原文已变更'));
        } else if (status==='already_applied') {
          assert(hunks.every(h=>h.status==='already_applied'));
          assert(locations.includes('已存在'));
        } else {
          assert(data.checks.some(c=>c.status==='failed' && c.name==='Python 语法'));
          await checks.getByText('未通过',{exact:true}).waitFor();
        }
        await shot(status+'-'+screen,status==='blocked'?checks:result);
      }
    };

    for (const [screen,size] of [['desktop',{width:1280,height:820}],['mobile',{width:390,height:844}]]) {
      await page.setViewportSize(size);
      await page.goto(url+'/#'+new URLSearchParams({page:'task',repo:base,task}));
      await open.click();
      assert.equal(await picker.inputValue(),'');
      assert(await run.isDisabled());
      const ids = await picker.locator('option').evaluateAll(nodes=>nodes.map(n=>n.value).filter(Boolean));
      assert.deepEqual(ids.sort(),Object.values(targets).map(t=>t.target_id).sort());
      for (const status of ['ready','conflict','already_applied','blocked']) await preview(status,screen);
      await picker.selectOption('');
      await result.waitFor({state:'detached'});
      assert(await run.isDisabled());
      await page.keyboard.press('Escape');
      await modal.waitFor({state:'detached'});
    }
    assert.deepEqual(posts,expectedPosts);
    assert.deepEqual(issues,[]);
    console.log('Chrome trial: desktop/mobile, 8 bound previews, relocated patch, conflict, already applied, static failure and target reset passed.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
