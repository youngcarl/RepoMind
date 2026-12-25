// Check on-demand audit results and navigation against fixture payloads.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const origins = {recorded:'远程登记',replay:'示例回放',unavailable:'记录缺失'};
const coverage = {full:'完整覆盖',partial:'部分覆盖',none:'未覆盖'};
const stageNames = {planning:'规划',edit:'编辑',repair:'修正'};
const states = {unique:'唯一匹配',ambiguous:'存在歧义',missing:'允许范围内未找到'};

async function check(url,out,page,token,item,status,screen) {
  const issues = [], loads = [];
  const api = url+'/api/tasks/'+item.task_id+'/references';
  page.on('request',req=>{
    if (new URL(req.url()).pathname.endsWith('/references')) loads.push(req.url());
  });
  await page.route('**/*',route=>{
    const request = route.request();
    const address = new URL(request.url());
    if (address.origin===url && request.method()==='GET') return route.continue();
    issues.push(['blocked',request.method(),address.pathname]);
    return route.abort('blockedbyclient');
  });
  page.on('pageerror',err=>issues.push(err.message));
  page.on('response',r=>{
    if (r.status()===401 && r.url()===url+'/api/session') return;
    if (r.status()>=400) issues.push([new URL(r.url()).pathname,r.status()]);
  });
  const launch = page.getByRole('button',{name:'变更依据',exact:true});
  const modal = page.getByRole('dialog',{name:'变更依据',exact:true});
  const origin = modal.getByRole('status').filter({hasText:origins[status]});
  const region = name=>modal.getByRole('region',{name,exact:true});
  const inspect = modal.getByRole('button',{name:'核对需求引用',exact:true});
  const report = region('需求核对');
  const article = mention=>report.getByRole('article',{name:'点名 '+mention,exact:true});
  const shot = async (name,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
    for (const element of [modal,focus]) {
      assert(await element.evaluate(el=>{
        const box = el.getBoundingClientRect();
        return box.left>=-1 && box.right<=innerWidth+1 && box.top<innerHeight &&
          box.bottom>0 && el.scrollWidth<=el.clientWidth+1;
      }),'clipped references: '+name);
    }
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'references-'+name+'-'+screen+'.jpg'),bytes);
  };
  const jump = async (node,span)=>{
    await node.getByRole('button',{name:/^查看原文 /}).click();
    await modal.waitFor({state:'detached'});
    await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('page')==='files');
    const params = new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert.equal(params.get('repo'),item.repo);
    assert.equal(params.get('path'),span.path);
    assert.equal(params.get('start'),String(span.start));
    assert.equal(params.get('end'),String(span.end));
    const rows = page.locator('.source-row.highlighted');
    await rows.first().waitFor();
    assert.equal(await rows.count(),span.end-span.start+1);
    assert.equal(await rows.first().locator('.gutter').textContent(),String(span.start));
    assert.equal(await rows.last().locator('.gutter').textContent(),String(span.end));
    const original = (await rows.locator('code').allTextContents()).join('\n');
    assert(original.includes('返回整单优惠额') && original.includes('return 0'));
    assert(!original.includes('THRESHOLD_CENTS'));
  };

  const route = new URLSearchParams({repo:item.repo,page:'task',task:item.task_id,tab:'diff'});
  await page.goto(url+'/#'+route);
  await page.getByLabel('访问密钥').fill(token);
  await page.getByRole('button',{name:'登录',exact:true}).click();
  const pending = page.waitForResponse(r=>r.url()===url+'/api/tasks/'+item.task_id+'/evidence');
  await launch.click();
  const response = await pending;
  assert.equal(response.status(),200);
  const data = await response.json();
  for (const key of ['task_id','mode','revision','patch_sha256']) assert.equal(data[key],item[key],key);
  assert.equal(data.status,status);
  await origin.waitFor();
  assert.deepEqual(loads,[],'opening evidence should not request any audit data');
  assert.equal(await report.count(),0);
  let result;
  if (status==='unavailable') {
    // The entry point is suppressed. Check the historical endpoint separately.
    assert.equal(await inspect.count(),0);
    result = await page.request.get(api,{
      headers:{Authorization:'Bearer '+token},maxRedirects:0,
    });
  } else {
    const pending = page.waitForResponse(r=>r.url()===api);
    await inspect.click();
    result = await pending;
  }
  assert.equal(result.status(),200);
  const json = await result.json();
  const {repo,...expected} = item;
  if (status==='unavailable') assert(json.reason);
  else assert.equal(json.reason,null);
  assert.deepEqual(json,{...expected,status,reason:json.reason,omitted:0});
  if (status==='unavailable') {
    await shot(status,origin);
  } else if (status==='replay') {
    await report.getByText(/未识别到明确点名/).waitFor();
    assert.equal(await report.getByRole('article').count(),0);
    await shot(status,report);
    await modal.getByRole('button',{name:'收起需求核对',exact:true}).click();
    await report.waitFor({state:'detached'});
    assert.equal(await inspect.getAttribute('aria-expanded'),'false');
  } else {
    await report.waitFor();
    await shot('stages',report);
    assert.equal(await report.getByRole('article').count(),item.items.length);
    for (const entry of item.items) {
      const node = article(entry.mention);
      const text = await node.innerText();
      assert(text.includes(states[entry.state]),entry.mention);
      assert(await node.evaluate(el=>el.scrollWidth<=el.clientWidth+1),entry.mention+' overflow');
      const rows = node.locator('.ref-candidate');
      assert.equal(await rows.count(),entry.total);
      for (const [i,c] of entry.candidates.entries()) {
        const row = rows.nth(i);
        const content = await row.innerText();
        const range = 'L'+c.start+(c.end>c.start?'–'+c.end:'');
        const name = '查看原文 '+c.path+' '+range;
        assert.equal(await row.getByRole('button',{name,exact:true}).count(),1,name);
        assert.equal(await row.getByText('固定',{exact:true}).count(),Number(c.pinned));
        assert(content.includes(c.path));
        if (c.symbol) assert(content.includes(c.symbol));
        assert(content.includes(c.hunks.length?'涉及区块':'未涉及变更'));
        const actual = content.match(/完整覆盖|部分覆盖|未覆盖/g)||[];
        assert.deepEqual(actual,c.coverage.map(g=>coverage[g]),entry.mention);
        for (const {stage,seq} of item.stages) {
          assert(content.replace(/\s/g,'').includes(stageNames[stage]+'#'+seq),content);
        }
        assert.equal(await row.getByRole('button',{name:/^定位区块 /}).count(),c.hunks.length);
        for (const number of c.hunks) {
          const label = '定位区块 '+c.path+' #'+number;
          await row.getByRole('button',{name:label,exact:true}).click();
          const focus = region('区块覆盖').locator('.ev-hunk:focus');
          await focus.waitFor();
          await focus.getByText(c.path,{exact:true}).waitFor();
          await focus.getByText('区块 '+number,{exact:true}).waitFor();
        }
      }
    }
    await shot('ambiguous',article('pricing.py'));
    await shot('boundary',article('CheckoutTests.test_receipt_records_total'));
    await jump(article('discount_for'),item.items[0].candidates[0]);
  }
  assert.deepEqual(loads,status==='unavailable'?[]:[api]);
  assert.deepEqual(issues,[]);
}

(async () => {
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {token,cases} = JSON.parse(fs.readFileSync(0,'utf8'));
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    for (const [screen,viewport] of [['desktop',{width:1280,height:820}],['mobile',{width:390,height:844}]]) {
      for (const [status,item] of Object.entries(cases)) {
        const page = await browser.newPage({viewport,serviceWorkers:'block'});
        page.setDefaultTimeout(7500);
        try {
          await check(url,out,page,token,item,status,screen);
          console.log('References: '+screen+' '+status+' passed.');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
