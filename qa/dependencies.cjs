// Two real snapshot directions, a no-op and more records than the display budget.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const button = (root,name)=>root.getByRole('button',{name,exact:true});
const region = (root,name)=>root.getByRole('region',{name,exact:true});
const expected = (links,loops)=>({
  edge_count:links.length,
  edges:links.slice(0,40).map(([source,target])=>({source,target})),
  group_count:loops.length,
  pair_count:loops.reduce((sum,c)=>sum+c.pairs,0),
  cycles:loops.slice(0,8),
});
const added = expected([
  ['rules/receipt.py','rules/checks.py'],
  ['worker/retry.py','worker/startup.py'],
],[{loop:['worker/retry.py','worker/startup.py','worker/buffer.py','worker/retry.py'],size:3,pairs:3}]);
const removed = expected([['ui/panel.ts','ui/summary.ts']],[
  {loop:['ui/panel.ts','ui/summary.ts','ui/panel.ts'],size:2,pairs:1},
]);
const empty = expected([],[]);

async function check(page,url,out,fixtures,screen) {
  const {token,base,head,stable,many,mesh_edges,sources} = fixtures;
  const mesh = expected(mesh_edges,Array.from({length:14},(_,i)=>{
    const lane = 'mesh/lane_'+String(i).padStart(2,'0');
    return {loop:[lane+'_0.py',lane+'_1.py',lane+'_0.py'],size:2,pairs:1};
  }));
  const api = '/api/compare/dependencies';
  const issues = [], loads = [];
  let checks = 0;
  await page.context().route('**/*',route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      if (u.pathname===api) loads.push(u);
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
  const trigger = button(page,'检查依赖变化');
  const swap = button(page,'交换快照');
  const modal = page.getByRole('dialog',{name:'依赖变化',exact:true});
  const summary = region(modal,'依赖变化摘要');
  const pick = side=>page.getByRole('combobox',{name:side+'快照',exact:true});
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
    fs.writeFileSync(path.join(out,'dependencies-'+label+'-'+screen+'.jpg'),data);
  };
  const close = async ()=>{
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
  };
  const side = async (isNew,repo,delta)=>{
    const verb = isNew?'新增':'移除', loop = isNew?'新增':'解除';
    const label = isNew?'目标源码 ':'基准源码 ';
    const root = region(modal,verb+'依赖');
    const cycles = region(root,loop+'循环');
    const edges = region(root,verb+'导入');
    await fits(root,verb);
    const text = await root.innerText();
    assert(text.includes(repo.name) && text.includes(repo.revision.slice(0,8)));
    assert.deepEqual(await root.locator('dt').allTextContents(),['导入边','互达文件对','强连通组']);
    assert.deepEqual(await root.locator('dd').allTextContents(),
      [delta.edge_count,delta.pair_count,delta.group_count].map(String));
    const paths = async loc=>loc.getByRole('button').evaluateAll(nodes=>
      nodes.map(node=>node.getAttribute('aria-label')));
    assert.deepEqual(await paths(edges),delta.edges.flatMap(e=>[label+e.source,label+e.target]));
    assert.equal(await cycles.getByRole('list').count(),delta.cycles.length);
    for (const [i,cycle] of delta.cycles.entries()) {
      const list = cycles.getByRole('list',{name:'循环路径 '+(i+1),exact:true});
      assert.deepEqual(await paths(list),cycle.loop.map(p=>label+p));
      assert(text.includes(cycle.size+' 个文件'));
      assert(text.includes(cycle.pairs+' 对'+loop+'互达'));
    }
    if (delta.group_count>8) assert(text.includes('仅展示前 8 组，共 14 组'));
    if (delta.edge_count>40) assert(text.includes('仅展示前 40 条，共 54 条'));
  };
  const inspect = async (left,right,plus,minus,renamed)=>{
    await trigger.waitFor();
    await fits(trigger,'trigger');
    assert.equal(await pick('基准').inputValue(),left.id);
    assert.equal(await pick('目标').inputValue(),right.id);
    assert.equal(loads.length,checks,'an explicit click must start each check');
    const next = page.waitForResponse(r=>new URL(r.url()).pathname===api);
    await trigger.click();
    const response = await next;
    assert.equal(response.status(),200);
    assert.equal(loads.length,++checks);
    const params = loads.at(-1).searchParams;
    assert.equal(params.size,2);
    assert.deepEqual(Object.fromEntries(params),{base:left.id,head:right.id});
    assert.deepEqual(await response.json(),{base:left,head:right,renamed,added:plus,removed:minus});
    await summary.waitFor();
    await fits(modal,'dialog');
    const note = await summary.innerText();
    assert(note.includes('已对齐 '+renamed+' 个纯改名文件'));
    assert(note.includes('首条连线为变化的导入边'));
    await side(true,right,plus);
    await side(false,left,minus);
    assert.equal((await modal.innerText()).includes('未发现静态导入或循环关系变化'),
      plus===empty && minus===empty);
  };
  const source = async (section,prefix,repo,file)=>{
    await button(region(modal,section),prefix+'源码 '+file).first().click();
    await modal.waitFor({state:'detached'});
    await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
    const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert.equal(params.get('repo'),repo.id);
    assert.equal(params.get('path'),file);
    const code = page.locator('.source-row code');
    await code.first().waitFor();
    assert.deepEqual(await code.allTextContents(),sources[file].trimEnd().split('\n'));
    await page.goBack();
    await trigger.waitFor();
  };

  const hash = new URLSearchParams({page:'compare',repo:base.id,base:base.id,head:head.id});
  await page.goto(url+'/#'+hash);
  await page.getByLabel('访问密钥').fill(token);
  await button(page,'登录').click();
  await inspect(base,head,added,removed,1);
  await shot('overview',summary);
  if (screen==='mobile') {
    await shot('added',region(modal,'新增依赖'));
    await shot('removed',region(modal,'移除依赖'));
  }
  await source('新增循环','目标',head,'worker/retry.py');
  await swap.click();
  await inspect(head,base,removed,added,1);
  await shot('reversed',summary);
  await close();
  await swap.click();
  await inspect(base,head,added,removed,1);
  await source('移除导入','基准',base,'ui/panel.ts');

  await swap.click();
  await pick('目标').selectOption(stable.id);
  await inspect(head,stable,empty,empty,0);
  await shot('unchanged',summary);
  await close();
  await pick('目标').selectOption(many.id);
  await inspect(head,many,mesh,empty,0);
  await shot('limits',summary);
  await close();
  await swap.click();
  await inspect(many,head,empty,mesh,0);
  await close();
  assert.equal(loads.length,6);
  assert.deepEqual(issues,[]);
}

(async()=>{
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const fixtures = JSON.parse(fs.readFileSync(0,'utf8'));
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    for (const [screen,viewport] of [['desktop',{width:1280,height:820}],['mobile',{width:390,height:844}]]) {
      const page = await browser.newPage({viewport,serviceWorkers:'block'});
      page.setDefaultTimeout(6000);
      try {
        await check(page,url,out,fixtures,screen);
        console.log(screen+': 6 dependency checks, both source jumps, pure rename, SCC, unaffected and capped views passed.');
      } finally {
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
