const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');

const labels = {full:'完整检索',lexical:'关闭图扩展',body:'仅正文',identifier:'标识符增强'};
const rules = {compact:'忽略分隔符',typo:'单处拼写差异',initials:'首字母',suffix:'路径后缀'};
const format = new Intl.NumberFormat('en-US',{useGrouping:false,maximumSignificantDigits:5});

(async () => {
  const [url,out,reportPath] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {sample,task,typescript,target,baseline} = JSON.parse(fs.readFileSync(0,'utf8'));
  const desktop = {width:1280,height:820}, mobile = {width:390,height:844};
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({viewport:desktop,serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(7000);
    await page.context().route('**/*',route=>{
      const request = route.request();
      const address = new URL(request.url());
      // A diagnostic uses POST solely to keep the query out of URL logs.
      if (address.origin===url) {
        if (request.method()==='GET') return route.continue();
        if (request.method()==='POST' && [sample,typescript].some(repo=>
          address.pathname==='/api/repos/'+repo+'/search/diagnose')) {
          const payload = request.postDataJSON();
          if (Object.hasOwn(labels,payload.mode) && typeof payload.query==='string' &&
              Object.keys(payload).length===2) return route.continue();
        }
      }
      errors.push(['blocked',request.method(),address.pathname]);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',e=>errors.push(e.message));
    page.on('response',r=>{if (r.status()>=400) errors.push([new URL(r.url()).pathname,r.status()]);});

    const modal = page.getByRole('dialog',{name:'搜索代码',exact:true});
    const button = name=>page.getByRole('button',{name,exact:true});
    const region = name=>modal.getByRole('region',{name,exact:true});
    const toggle = button('检索诊断');
    const input = modal.getByRole('searchbox');
    const lab = modal.getByRole('link',{name:'查看标识符实验报告',exact:true});
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.evaluate(el=>el.scrollIntoView({block:'nearest',behavior:'instant'}));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
      for (const el of [modal,focus]) {
        assert(await el.evaluate(node=>{
          const box = node.getBoundingClientRect();
          return box.left>=-1 && box.right<=innerWidth+1 && box.bottom>0 && box.top<innerHeight &&
            node.scrollWidth<=node.clientWidth+1;
        }),'clipping in '+name);
      }
      const bytes = await page.screenshot({type:'jpeg',quality:82,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'identifier-'+name+'.jpg'),bytes);
    };
    const ordinary = async (query,trigger)=>{
      const pending = page.waitForResponse(r=>r.request().method()==='GET' &&
        r.url()===url+'/api/repos/'+sample+'/search?q='+encodeURIComponent(query));
      await trigger();
      assert.deepEqual(await (await pending).json(),baseline[query]);
      assert.equal(await toggle.getAttribute('aria-pressed'),'false');
      assert.equal(await button('标识符增强').count(),0);
      assert.equal(await lab.count(),0);
      assert.equal(await button('查看评分 #1').count(),0);
    };
    const diagnose = async (mode,query,trigger=()=>input.fill(query))=>{
      const pending = page.waitForResponse(r=>r.url().endsWith('/search/diagnose') &&
        r.request().method()==='POST' && r.request().postDataJSON().mode===mode &&
        r.request().postDataJSON().query===query);
      await trigger();
      const response = await pending;
      assert.equal(response.status(),200);
      const data = await response.json();
      assert.equal(data.mode,mode);
      assert.equal(await button(labels[mode]).getAttribute('aria-pressed'),'true');
      if (data.results.length) await button('查看评分 #1').waitFor();
      else await modal.getByText(/没有匹配的片段/).waitFor();
      for (const hit of data.results) {
        const total = hit.direct+hit.graph+(hit.identifier??0);
        assert(Math.abs(hit.score-total)<1e-9);
        if (mode==='identifier') {
          assert.equal(hit.identifier,hit.alignment?.contribution??0);
          if (!hit.identifier) assert.equal(hit.alignment,null);
        } else {
          assert(!('identifier' in hit || 'alignment' in hit));
        }
      }
      return data.results;
    };
    const explain = async (hit,name,match=null)=>{
      await button('查看评分 #'+hit.rank).click();
      const proof = region('评分依据 #'+hit.rank);
      const details = region('标识符匹配 #'+hit.rank);
      await proof.waitFor();
      const numbers = proof.locator('.score-equation b');
      const parts = [hit.direct,hit.graph,hit.identifier,hit.score].filter(n=>n!==undefined);
      assert.deepEqual(await numbers.allTextContents(),parts.map(n=>format.format(n)));
      assert.deepEqual(await numbers.evaluateAll(ns=>ns.map(n=>Number(n.title))),parts);
      if (match) {
        assert.deepEqual(hit.alignment,match);
        await details.getByText(rules[match.rule],{exact:true}).waitFor();
        assert.deepEqual(await details.locator('dd code').allTextContents(),[match.query,match.target]);
        assert.deepEqual(await details.locator('dt').allTextContents(),['查询',match.field==='symbol'?'符号':'路径']);
        assert.equal(await details.locator('header b').getAttribute('title'),String(match.contribution));
      } else {
        assert.equal(await details.count(),0);
        if ('identifier' in hit) await proof.getByText(/未匹配标识符/).waitFor();
      }
      await shot(name,proof);
    };
    const jump = async hit=>{
      await button('定位结果 #'+hit.rank).click();
      await modal.waitFor({state:'detached'});
      const hash = new URLSearchParams(new URL(page.url()).hash.slice(1));
      assert.deepEqual([hash.get('path'),Number(hash.get('start')),Number(hash.get('end'))],
        [hit.path,hit.start,hit.end]);
      const selected = page.locator('.source-row.highlighted code');
      await selected.first().waitFor();
      assert.equal((await selected.allTextContents()).join('\n'),hit.snippet);
    };

    await page.goto(url+'/#'+new URLSearchParams({page:'task',repo:sample,task}));
    await button('评审变更').waitFor();
    await page.keyboard.press('Control+k');
    const exact = 'discount_for';
    await ordinary(exact,()=>input.fill(exact));
    const full = await diagnose('full',exact,()=>toggle.click());
    assert.equal(full[0].symbol,exact);
    await explain(full[0],'legacy-desktop');
    await diagnose('lexical',exact,()=>button('完整检索').press('ArrowRight'));
    await diagnose('body',exact,()=>button('关闭图扩展').press('ArrowRight'));
    const enhanced = await diagnose('identifier',exact,()=>button('仅正文').press('ArrowRight'));
    const primary = enhanced[0];
    assert.equal(primary.direct,full[0].direct);
    assert(primary.direct>0 && primary.identifier>0);
    await explain(primary,'combined-desktop',{query:exact,target:exact,field:'symbol',rule:'compact',contribution:7});
    // Symbol bonuses must not amplify the one-hop graph contribution.
    for (const hit of enhanced) {
      const previous = full.find(r=>r.path===hit.path && r.start===hit.start);
      if (previous) assert.equal(hit.graph,previous.graph);
    }
    const [compact] = await diagnose('identifier','discountfor');
    assert.equal(compact.path,'shop/pricing.py');
    assert.equal(compact.direct+compact.graph,0);
    await explain(compact,'compact-desktop',{query:'discountfor',target:exact,field:'symbol',rule:'compact',contribution:7});
    const popup = page.waitForEvent('popup');
    await lab.click();
    const report = await popup;
    await report.locator('#holdout details').first().waitFor({timeout:7000});
    assert.equal(report.url(),url+'/identifier-lab.html');
    assert.equal(await report.evaluate(()=>window.opener),null);
    const counts = async tab=>tab.locator('section[id]').evaluateAll(nodes=>
      Object.fromEntries(nodes.map(n=>[n.id,n.querySelectorAll('details').length])));
    const sections = await counts(report);
    assert.deepEqual([sections.dev,sections.holdout,sections.legacy],[24,24,36]);
    for (const key of ['joined','acronyms','missing','paths']) assert(sections[key]>0);
    await report.close();
    // Same text, ordinary GET: no implicit use of experimental rank or diagnostics.
    await ordinary('discountfor',()=>toggle.click());
    await modal.getByText(/没有匹配的结果/).waitFor();
    await input.fill(exact);
    await modal.getByRole('button').filter({hasText:'shop/pricing.py'}).first().waitFor();
    await modal.getByRole('button',{name:'关闭',exact:true}).click();
    await modal.waitFor({state:'detached'});

    await page.setViewportSize(mobile);
    await page.keyboard.press('Control+k');
    await toggle.click();
    assert.equal(await button('完整检索').getAttribute('aria-pressed'),'true');
    await button('标识符增强').click();
    const [ordinaryTerm] = await diagnose('identifier','退款');
    assert.equal(ordinaryTerm.alignment,null);
    await explain(ordinaryTerm,'no-bonus-mobile');
    const [typo] = await diagnose('identifier','discunt_for');
    await explain(typo,'typo-mobile',{query:'discunt_for',target:exact,field:'symbol',rule:'typo',contribution:4});
    await jump(typo);

    await page.goto(url+'/#'+new URLSearchParams({page:'files',repo:typescript,path:target}));
    await page.getByRole('heading',{name:target,exact:true}).waitFor();
    await page.keyboard.press('Control+k');
    await toggle.click();
    await button('完整检索').press('ArrowLeft');
    assert.deepEqual(await diagnose('identifier','cidd'),[]);
    const [initials] = await diagnose('identifier','CIDD');
    assert.equal(initials.path,target);
    await explain(initials,'initials-mobile',{query:'CIDD',target:'calculateInvoiceDueDate',field:'symbol',rule:'initials',contribution:4.5});
    await page.setViewportSize(desktop);
    const [suffix] = await diagnose('identifier','PAYMENTS\\SETTLEMENT');
    assert.equal(suffix.path,target);
    await explain(suffix,'suffix-desktop',{query:'PAYMENTS/SETTLEMENT',target,field:'path',rule:'suffix',contribution:9});
    await jump(suffix);
    const offline = await browser.newContext({offline:true,javaScriptEnabled:false,viewport:mobile});
    const view = await offline.newPage();
    const source = pathToFileURL(reportPath).href;
    view.on('request',r=>{if (r.url()!==source) errors.push('Unexpected resource in offline report');});
    await view.goto(source);
    assert.equal(await view.locator('script').count(),0);
    assert.deepEqual(await counts(view),sections);
    const item = view.locator('#holdout details').first();
    await item.locator('summary').click();
    assert.notEqual(await item.getAttribute('open'),null);
    assert(await view.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const reportBytes = await view.screenshot({type:'jpeg',quality:82,scale:'css'});
    assert(reportBytes.length<500000);
    fs.writeFileSync(path.join(out,'identifier-report-mobile.jpg'),reportBytes);
    await offline.close();
    assert.deepEqual(errors,[]);
    console.log('Chrome identifiers: all four modes, compact/typo/initials/suffix, exact score arithmetic, highlighted source and default restoration passed.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
