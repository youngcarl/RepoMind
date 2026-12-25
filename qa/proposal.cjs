// Reviewer view: proposal data must be requested explicitly and remain read-only.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const button = (root,name)=>root.getByRole('button',{name,exact:true});
const region = (root,name)=>root.getByRole('region',{name,exact:true});
const expected = (links,loops)=>({
  edge_count:links.length,
  edges:links.map(([source,target])=>({source,target})),
  group_count:loops.length,
  pair_count:loops.reduce((sum,c)=>sum+c.pairs,0),
  cycles:loops,
});
const added = expected([
  ['rules/receipt.py','rules/checks.py'],
  ['worker/retry.py','worker/ingest.py'],
],[{loop:['worker/retry.py','worker/ingest.py','worker/buffer.py','worker/retry.py'],size:3,pairs:3}]);
const removed = expected([['ui/panel.ts','ui/summary.ts']],[
  {loop:['ui/panel.ts','ui/summary.ts','ui/panel.ts'],size:2,pairs:1},
]);
const empty = expected([],[]);

async function check(page,url,out,record,screen,originals,token) {
  const api = url+'/api/tasks/'+record.task_id+'/dependencies';
  const issues = [], loads = [];
  let checks = 0, staleOnce = false, captured;
  await page.context().route('**/*',async route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      if (u.pathname.endsWith('/dependencies')) loads.push(req.url());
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
  const trigger = button(page,'检查提案依赖');
  const modal = page.getByRole('dialog',{name:'提案依赖',exact:true});
  const summary = region(modal,'依赖变化摘要');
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
    fs.writeFileSync(path.join(out,'proposal-'+label+'-'+screen+'.jpg'),data);
  };
  const side = async (isNew,delta)=>{
    const verb = isNew?'新增':'移除', loop = isNew?'新增':'解除';
    const label = file=>(isNew && record.changed.includes(file)?'查看提案变更 ':'基准源码 ')+file;
    const root = region(modal,verb+'依赖');
    const cycles = region(root,loop+'循环');
    const edges = region(root,verb+'导入');
    await fits(root,verb);
    const text = await root.innerText();
    assert(text.includes((isNew?record.candidate_revision:record.revision).slice(0,8)));
    assert.deepEqual(await root.locator('dt').allTextContents(),['导入边','互达文件对','强连通组']);
    assert.deepEqual(await root.locator('dd').allTextContents(),
      [delta.edge_count,delta.pair_count,delta.group_count].map(String));
    const paths = async loc=>loc.getByRole('button').evaluateAll(nodes=>
      nodes.map(node=>node.getAttribute('aria-label')));
    assert.deepEqual(await paths(edges),delta.edges.flatMap(e=>[label(e.source),label(e.target)]));
    assert.equal(await cycles.getByRole('list').count(),delta.cycles.length);
    for (const [i,cycle] of delta.cycles.entries()) {
      const list = cycles.getByRole('list',{name:'循环路径 '+(i+1),exact:true});
      assert.deepEqual(await paths(list),cycle.loop.map(label));
      assert(text.includes(cycle.size+' 个文件'));
      assert(text.includes(cycle.pairs+' 对'+loop+'互达'));
    }
  };
  const inspect = async (control=trigger)=>{
    await control.waitFor();
    await fits(control,'entry');
    assert.equal(loads.length,checks,'inspector must not prefetch');
    const pending = page.waitForResponse(r=>r.url()===api);
    await control.click();
    const response = await pending;
    assert.equal(response.status(),200);
    assert.deepEqual(loads,Array(++checks).fill(api));
    const delta = token?{added,removed}:{added:empty,removed:empty};
    assert.deepEqual(await response.json(),{...record,...delta});
    await summary.waitFor();
    await fits(modal,'dialog');
    await fits(summary,'summary');
    assert((await summary.innerText()).includes('内存重放'));
    assert.deepEqual(await summary.locator('dt').allTextContents(),['候选版本','基准版本','补丁 SHA-256']);
    assert.deepEqual(await summary.locator('dd').allTextContents(),[
      record.candidate_revision,record.revision,record.patch_sha256,
    ]);
    await side(true,delta.added);
    await side(false,delta.removed);
    assert.equal((await modal.innerText()).includes('未发现静态导入或循环关系变化'),!token);
  };
  const source = async (group,file)=>{
    await button(region(modal,group),'基准源码 '+file).first().click();
    await modal.waitFor({state:'detached'});
    await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
    const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert.equal(params.get('repo'),record.repo_id);
    assert.equal(params.get('path'),file);
    const lines = page.locator('.source-row code');
    await lines.first().waitFor();
    assert.deepEqual(await lines.allTextContents(),originals[file].trimEnd().split('\n'));
    await page.goBack();
    await trigger.waitFor();
  };
  const diff = file=>page.locator('details.panel.diff').filter({has:page.getByText(file,{exact:true})});
  const collapse = async file=>{
    const box = diff(file);
    if (await box.evaluate(el=>el.open)) await box.locator('summary .file-path').click();
    assert(!await box.evaluate(el=>el.open));
  };
  const locate = async (group,file,line)=>{
    const before = page.url();
    await button(region(modal,group),'查看提案变更 '+file).first().click();
    await modal.waitFor({state:'detached'});
    const box = diff(file);
    await box.locator('summary:focus').waitFor();
    assert(await box.evaluate(el=>el.open));
    assert((await box.locator('.row.add code').allTextContents()).includes(line));
    assert.equal(page.url(),before,'must focus the patch, not the baseline');
    return box;
  };
  const hash = new URLSearchParams({repo:record.repo_id,page:'task',task:record.task_id,tab:'diff'});
  await page.goto(url+'/#'+hash);
  if (token) {
    await page.getByLabel('访问密钥').fill(token);
    await button(page,'登录').click();
  }
  await trigger.waitFor();
  if (!token) {
    await inspect();
    await shot('demo',summary);
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});

    // Confirm a mismatched SHA-256 cannot reuse the previous successful result.
    staleOnce = true;
    await trigger.press('Enter');
    const alert = modal.getByRole('alert');
    await alert.waitFor();
    assert.deepEqual(captured,{...record,added:empty,removed:empty});
    assert.deepEqual(loads,Array(++checks).fill(api));
    assert.match(await alert.innerText(),/不一致/);
    assert.equal(await summary.count(),0);
    assert.equal(await region(modal,'新增依赖').count(),0);
    await shot('stale',alert);
    await inspect(button(modal,'重试'));
    assert.equal(await alert.count(),0);
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
  } else {
    // Prove that a closed diff is reopened, not just scrolled into view.
    await collapse('worker/retry.py');
    await inspect();
    await shot('review',summary);
    if (screen==='mobile') {
      await shot('added',region(modal,'新增依赖'));
      await shot('removed',region(modal,'移除依赖'));
    }
    const box = await locate('新增循环','worker/retry.py','import worker.ingest');
    await shot('focused',box);
    await collapse('rules/receipt.py');
    await inspect();
    await locate('新增导入','rules/receipt.py','import rules.checks');
    await inspect();
    await source('新增循环','worker/ingest.py');
    // Despite being edited, this path on a removed edge must resolve to old TS.
    await inspect();
    await source('移除导入','ui/panel.ts');
  }
  assert.equal(loads.length,token?4:3);
  assert.deepEqual(issues,[]);
}

(async()=>{
  const [url,control,out] = process.argv.slice(2);
  for (const origin of [url,control]) assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {review,replay,token,originals} = JSON.parse(fs.readFileSync(0,'utf8'));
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
          await check(page,origin,out,record,screen,originals,key);
          console.log(screen+': '+(key?'recorded candidate, 2 diff jumps, 2 original files':'demo zero changes, stale hash rejection, live retry')+' passed.');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
