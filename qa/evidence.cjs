// Reconstruct each selected range from the baseline source rendered by Chrome.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const origins = {recorded:'远程登记',replay:'示例回放',unavailable:'记录缺失'};
const coverage = {full:'完整覆盖',partial:'部分覆盖',none:'未覆盖'};
const range = s=>'L'+s.start+':'+s.start_column+' – L'+s.end+':'+s.end_column;
const sorted = spans=>[...spans].sort((a,b)=>a.path.localeCompare(b.path)||a.start-b.start);

async function check(url,out,page,token,item,status,screen) {
  const issues = [];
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
  const windows = region('编辑窗口');
  const retrieval = region('规划检索');
  const hunks = region('区块覆盖');
  const shot = async (name,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'start',behavior:'instant'}));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
    for (const element of [modal,focus]) {
      assert(await element.evaluate(el=>{
        const box = el.getBoundingClientRect();
        return box.left>=-1 && box.right<=innerWidth+1 && box.top<innerHeight &&
          box.bottom>0 && el.scrollWidth<=el.clientWidth+1;
      }),'clipped evidence: '+name);
    }
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'evidence-'+name+'-'+screen+'.jpg'),bytes);
  };
  const jump = async (region,span,label=range(span))=>{
    const name = '查看原文 '+span.path+' '+label;
    await region.getByRole('button',{name,exact:true}).click();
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
    if (!span.sha256) return;
    // Inclusive columns are Unicode code points, not JS UTF-16 code units. A span
    // may cover the LF after the last visible line or only part of that line.
    const lines = await rows.locator('code').allTextContents();
    const text = lines.map((line,i)=>Array.from(line+'\n').slice(
      i===0?span.start_column-1:0, i===lines.length-1?span.end_column:undefined
    ).join('')).join('');
    assert.equal(Array.from(text).length,span.characters);
    assert.equal(createHash('sha256').update(text,'utf8').digest('hex'),span.sha256);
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
  const summary = modal.locator('summary').filter({hasText:'完整摘要'});
  await summary.click();
  await modal.getByText(item.revision,{exact:true}).waitFor();
  await modal.getByText(item.patch_sha256,{exact:true}).waitFor();
  await summary.click();
  await shot(status,origin);

  if (status==='unavailable') {
    assert(data.reason);
    assert.equal(data.attempts,0);
    for (const key of ['hunks','windows','retrieval']) assert.deepEqual(data[key],[]);
    for (const section of [windows,retrieval,hunks]) assert.equal(await section.count(),0);
    assert.equal(await modal.getByRole('button',{name:/^查看原文 /}).count(),0);
    assert(!/编辑尝试 \d+ 次/.test(await modal.innerText()));
    await page.keyboard.press('Escape');
  } else {
    assert.equal(data.attempts,item.attempts);
    assert((await modal.innerText()).includes('编辑尝试 '+item.attempts+' 次'));
    assert.equal(data.hunks.length,3);
    assert(data.hunks.some(h=>h.insert_only) && data.hunks.some(h=>h.removed>0));
    const rows = hunks.locator('.ev-hunk');
    assert.equal(await rows.count(),data.hunks.length);
    for (const [i,h] of data.hunks.entries()) {
      const text = await rows.nth(i).innerText();
      assert(text.includes(h.path));
      assert.equal(h.edit_coverage,'full');
      assert.deepEqual(await rows.nth(i).locator('.ev-tags b').allTextContents(),
        [coverage[h.edit_coverage],coverage[h.retrieval_coverage]]);
    }
    for (const [name,section] of [['windows',windows],['retrieval',retrieval]]) {
      assert.deepEqual(sorted(data[name]),sorted(item[name]),name+' differs from fixture payload');
      const links = section.getByRole('button',{name:/^查看原文 /});
      assert.equal(await links.count(),item[name].length);
      assert.equal(await section.getByText('固定',{exact:true}).count(),item[name].filter(s=>s.pinned).length);
      for (const span of item[name]) {
        const name = '查看原文 '+span.path+' '+range(span);
        assert.equal(await section.getByRole('button',{name,exact:true}).count(),1);
      }
      if (status==='recorded') {
        const pinned = item[name].find(s=>s.pinned);
        const hash = section.locator('summary').filter({hasText:pinned.sha256.slice(0,10)});
        await hash.click();
        await section.getByText(pinned.sha256,{exact:true}).waitFor();
        await shot(name,section);
      }
    }
    // Return to the same task after a full source navigation, then reopen the
    // panel and verify a second, independently clipped planner range.
    await jump(windows,item.windows.find(s=>s.pinned)||item.windows[0]);
    if (status==='recorded') {
      await page.goBack();
      await launch.click();
      await origin.waitFor();
      await jump(retrieval,item.retrieval.find(s=>s.characters===1100));
      await page.goBack();
      await launch.click();
      await origin.waitFor();
      const h = data.hunks.find(h=>h.removed>0);
      await jump(hunks,{path:h.path,start:h.base_start,end:h.base_start+h.base_lines-1},'区块 '+h.index);
    }
  }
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
          console.log('Evidence: '+screen+' '+status+' passed.');
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
