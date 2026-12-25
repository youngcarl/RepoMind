// Observed decoded response bodies. gzip9 is a reproducible estimate per file,
// not wire traffic. Playwright routing disables the HTTP cache, so repeat visits
// in the same document check actual JS module reuse, not browser disk caching.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const isInsightsStyle = file=>/^\/assets\/InsightsView-.*\.css$/.test(file);
const modules = ['SearchBox','ProposalReport','DecisionLab','InsightsView','InboxView','CompareView'];
const feature = url=>modules.find(name=>url.startsWith('/assets/'+name+'-') && url.endsWith('.js'));
const button = (root,name)=>root.getByRole('button',{name,exact:true});
const panel = (page,name)=>page.getByRole('region',{name,exact:true});

// If a JS module preload fails, Chromium may transparently try import() again.
// Test both a single missing stylesheet GET and a script outage through reload.
const targetOf = mode=>mode==='style'?isInsightsStyle:p=>feature(p)==='InsightsView';
async function open(browser,origin,width,failure) {
  const page = await browser.newPage({viewport:{width,height:840},serviceWorkers:'block'});
  page.setDefaultTimeout(8500);
  const errors = [], requests = [], jobs = [];
  const faults = new Set();
  let restored = false;
  await page.context().route('**/*',route=>{
    const req = route.request(), url = new URL(req.url());
    if (url.origin!==origin || req.method()!=='GET') {
      errors.push([req.method(),url.pathname]);
      return route.abort('blockedbyclient');
    }
    requests.push(url.pathname);
    if (failure && !restored && targetOf(failure)(url.pathname)) {
      faults.add(req);
      if (failure==='style') restored = true;
      return route.abort('failed');
    }
    return route.continue();
  });
  page.on('pageerror',e=>errors.push(e.message));
  page.on('websocket',()=>errors.push('unexpected socket'));
  page.on('requestfailed',req=>{
    if (!faults.has(req)) errors.push([new URL(req.url()).pathname,req.failure()]);
  });
  page.on('response',response=>{
    const name = new URL(response.url()).pathname;
    if (response.status()>=400) errors.push([name,response.status()]);
    if (!failure && name.startsWith('/assets/') && /\.(js|css)$/.test(name)) {
      jobs.push(response.body().then(data=>({
        path:name,bytes:data.length,gzip9:zlib.gzipSync(data,{level:9}).length,
      })).catch(e=>{errors.push([name,e.message]);}));
    }
  });
  await page.goto(origin,{waitUntil:'networkidle'});
  await button(page,'评审变更').waitFor();
  await page.getByText('2 个文件变更',{exact:true}).waitFor();
  assert.deepEqual(requests.filter(feature),[],'a deferred feature was fetched on initial load');
  assert.deepEqual(errors,[]);
  return {page,requests,errors,jobs,restore:()=>{restored=true;return faults.size;}};
}

async function delivery(browser,origin,width) {
  const {page,requests,errors,jobs} = await open(browser,origin,width,false);
  const evidence = [], seen = new Set();
  const fetched = ()=>requests.filter(p=>p.startsWith('/assets/') && p.endsWith('.js'));
  const sample = async (name,expected)=>{
    const assets = (await Promise.all(jobs)).sort((a,b)=>a.path.localeCompare(b.path));
    assert.deepEqual(errors,[]);
    const js = assets.filter(a=>a.path.endsWith('.js'));
    const css = assets.filter(a=>a.path.endsWith('.css'));
    const sum = (files,field)=>files.reduce((total,file)=>total+file[field],0);
    assert(js.length>0);
    assert.deepEqual(js.map(a=>a.path).sort(),fetched().sort());
    if (expected) seen.add(expected);
    assert.deepEqual(fetched().map(feature).filter(Boolean).sort(),[...seen].sort(),name);
    const entry = {name,jsBytes:sum(js,'bytes'),jsGzip9:sum(js,'gzip9'),
      cssBytes:sum(css,'bytes'),jsFiles:js.length,assets};
    evidence.push(entry);
    console.log(width,name,'JS',entry.jsBytes,'gzip9',entry.jsGzip9,'files',entry.jsFiles);
    return entry;
  };
  const cold = await sample('initial');
  const once = async (chunk,name,section,dialog=false)=>{
    const prior = fetched();
    const reused = seen.has(chunk);
    if (!dialog && width<900) await button(page,'切换侧栏').click();
    if (chunk==='SearchBox') await page.keyboard.press('Control+k');
    else await button(page,name).click();
    if (dialog) {
      const modal = page.getByRole('dialog',{name,exact:true});
      await modal.waitFor();
      if (chunk==='DecisionLab') await panel(modal,section).waitFor();
      else if (chunk==='SearchBox') await button(modal,'检索诊断').waitFor();
      else await modal.getByText('版本与补丁摘要',{exact:true}).waitFor();
      await page.keyboard.press('Escape');
      await modal.waitFor({state:'detached'});
    } else {
      await panel(page,section).waitFor();
    }
    await sample(chunk+(reused?':repeat':':first'),chunk);
    if (reused) assert.deepEqual(fetched(),prior,'repeat added another JS fetch: '+name);
  };
  assert.equal(requests.filter(p=>p.endsWith('/call-impact')).length,0);
  for (const name of ['调用兼容性','测试变更审查','调用兼容性']) {
    await once('ProposalReport',name,null,true);
  }
  assert.equal(requests.filter(p=>p.endsWith('/call-impact')).length,2);
  assert.equal(requests.filter(p=>p.endsWith('/test-changes')).length,1);
  for (let pass=0;pass<2;pass++) await once('DecisionLab','评审挑战','候选补丁',true);
  for (let pass=0;pass<2;pass++) await once('SearchBox','搜索代码',null,true);
  for (let pass=0;pass<2;pass++) {
    await once('InsightsView','运行观测','运行观测仪表盘');
    await once('InboxView','评审收件箱','待办任务');
    await once('CompareView','快照对比','快照对比工作台');
  }
  await page.waitForLoadState('networkidle');
  assert.deepEqual(errors,[]);
  assert.equal(fetched().length,evidence.at(-1).jsFiles);
  await page.close();
  return {cold,steps:evidence.slice(1)};
}

async function recovery(browser,origin,width,out,mode) {
  const {page,requests,errors,restore} = await open(browser,origin,width,mode);
  const attempts = ()=>requests.filter(targetOf(mode));
  const shot = async (name,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    assert(await focus.evaluate(el=>{
      const box = el.getBoundingClientRect();
      return document.documentElement.scrollWidth<=innerWidth && box.left>=-1 && box.right<=innerWidth+1;
    }));
    const image = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(image.length<500000);
    fs.writeFileSync(path.join(out,'delivery-'+name+'-'+width+'.jpg'),image);
  };
  if (width<900) await button(page,'切换侧栏').click();
  await button(page,'运行观测').click();
  const alert = page.getByRole('alert').filter({hasText:'此功能未能加载'});
  await alert.waitFor();
  const previous = page.url();
  assert.equal(new URLSearchParams(new URL(previous).hash.slice(1)).get('page'),'insights');
  assert.match(await alert.innerText(),/检查网络.*重新加载/);
  if (mode==='style') await shot('offline',alert);
  const rejected = restore();
  assert(rejected>0);
  if (mode==='style') assert.equal(rejected,1);
  assert.equal(attempts().length,rejected);
  assert.equal(await panel(page,'运行观测仪表盘').count(),0);
  const nav = page.waitForEvent('framenavigated',frame=>frame===page.mainFrame());
  await button(alert,'重新加载').click();
  await nav;
  await panel(page,'运行观测仪表盘').waitFor();
  await page.waitForLoadState('networkidle');
  assert.equal(page.url(),previous);
  assert.equal(await page.evaluate(()=>performance.getEntriesByType('navigation')[0].type),'reload');
  assert.equal(await alert.count(),0);
  assert.equal(attempts().length,rejected+1);
  assert.equal(new Set(attempts()).size,1);
  assert.deepEqual(errors,[]);
  if (mode==='style') await shot('recovered',page.getByRole('heading',{name:'运行观测',level:1}));
  await page.close();
  console.log(width,'InsightsView',mode,'GETs blocked:',rejected,'alert and reload on same route passed.');
  return {failed:attempts()[0],rejected,retried:attempts().at(-1),route:'insights',sameURL:true};
}

// Routing in Playwright bypasses the HTTP cache. Use two *different* pages
// in one fresh context, with no interception, for a separate cache assertion.
async function warmNavigation(browser,origin) {
  const context = await browser.newContext({viewport:{width:1280,height:840},serviceWorkers:'block'});
  const errors = [], navigations = [];
  try {
    for (const warm of [false,true]) {
      const page = await context.newPage();
      page.setDefaultTimeout(10000);
      let api = 0;
      page.on('pageerror',error=>errors.push(error.message));
      page.on('response',response=>{
        const {origin:host,pathname} = new URL(response.url());
        const cc = response.headers()['cache-control'];
        if (host!==origin || response.request().method()!=='GET' || response.status()>=400)
          errors.push([pathname,response.status()]);
        if (pathname.startsWith('/api/')) {
          api++;
          if (cc!=='no-store') errors.push([pathname,cc]);
        }
        if (pathname==='/' && cc!=='no-cache') errors.push([pathname,cc]);
        if (pathname.startsWith('/assets/') && /\.(css|js)$/.test(pathname)
          && cc!=='public, max-age=31536000, immutable') errors.push([pathname,cc]);
      });
      await page.goto(origin,{waitUntil:'networkidle'});
      await button(page,'评审变更').waitFor();
      await button(page,'运行观测').click();
      await panel(page,'运行观测仪表盘').waitFor();
      await page.waitForLoadState('networkidle');
      const assets = await page.evaluate(()=>performance.getEntriesByType('resource')
        .filter(e=>/\/assets\/.*\.(css|js)$/.test(e.name))
        .map(e=>({path:new URL(e.name).pathname,transfer:e.transferSize,decoded:e.decodedBodySize}))
        .sort((a,b)=>a.path.localeCompare(b.path)));
      assert.deepEqual(errors,[]);
      assert(api>0);
      assert(assets.some(a=>feature(a.path)==='InsightsView'));
      assert(assets.some(a=>isInsightsStyle(a.path)));
      assert(assets.some(a=>a.path.startsWith('/assets/index-') && a.path.endsWith('.js')));
      for (const file of assets) {
        assert(file.decoded>0,file.path);
        assert.equal(file.transfer===0,warm,file.path);
      }
      navigations.push({warm,api,assets});
      await page.close();
    }
    const [cold,warm] = navigations.map(n=>n.assets.map(a=>[a.path,a.decoded]));
    assert.deepEqual(warm,cold);
    console.log('New tab:',warm.length,'cached assets; API responses still no-store.');
    return navigations;
  } finally {
    await context.close();
  }
}

(async()=>{
  const [origin,out] = process.argv.slice(2);
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const report = {browser:browser.version(),units:'Cumulative decoded bytes; gzip9 per JS response, not measured wire size.'};
    for (const width of [1280,390]) {
      report[width] = await delivery(browser,origin,width);
      report[width].recovery = await recovery(browser,origin,width,out,'style');
      report[width].scriptFailure = await recovery(browser,origin,width,out,'script');
    }
    report.httpCache = await warmNavigation(browser,origin);
    fs.writeFileSync(path.join(out,'delivery.json'),JSON.stringify(report,null,2)+'\n');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
