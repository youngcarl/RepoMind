// Browser acceptance: actual local service and file://, fixed public demo fixtures only.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const path=require('node:path');
const {pathToFileURL}=require('node:url');

(async()=>{
 const [url,out,reportPath]=process.argv.slice(2);
 const errors=[];
 const browser=await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
 const shot=async(view,name)=>{
    const bytes=await view.screenshot({type:'jpeg',quality:86,path:path.join(out,name+'.jpg')});
    assert(bytes.length<500000);
    assert(await view.evaluate(()=>document.documentElement.scrollWidth===innerWidth),name);
 };
 try {
    const page=await browser.newPage({viewport:{width:1280,height:820}});
    page.setDefaultTimeout(7000);
    page.on('pageerror',err=>errors.push(err.message));
    page.on('response',r=>{
      if(!r.url().startsWith(url+'/')||r.status()>=400)errors.push([r.url(),r.status()]);
    });
    const modal=page.getByRole('dialog');
    const btn=name=>page.getByRole('button',{name,exact:true});
    const proof=n=>page.getByRole('region',{name:'评分依据 #'+n,exact:true});
    const input=modal.getByRole('searchbox');
    const change=async(mode,fn,query='discount_for')=>{
      const done=page.waitForResponse(r=>r.url().endsWith('/search/diagnose') &&
        r.request().method()==='POST' && r.request().postDataJSON().mode===mode &&
        r.request().postDataJSON().query===query);
      await fn();
      const data=await (await done).json();
      assert.equal(data.mode,mode);
      if(data.results.length)await btn('查看评分 #1').waitFor();
      return data;
    };
    await page.goto(url);
    await btn('评审变更').waitFor();
    await page.keyboard.press('Control+k');
    await input.fill('discount_for');
    await modal.getByRole('button').filter({hasText:'shop/pricing.py'}).first().waitFor();
    const full=await change('full',()=>btn('检索诊断').click());
    assert.equal(full.results[0].symbol,'discount_for');
    assert(full.results[0].exact);
    await btn('查看评分 #1').click();
    await proof(1).getByText(/精确命中/).waitFor();
    await shot(page,'ranking-exact');
    const lexical=await change('lexical',()=>btn('关闭图扩展').click());
    assert(lexical.matched<full.matched&&lexical.results.every(item=>!item.graph));
    const body=await change('body',()=>btn('关闭图扩展').press('ArrowRight'));
    assert.equal(await btn('仅正文').getAttribute('aria-pressed'),'true');
    assert(body.results.every(r=>!r.via&&!r.exact));
    // React Query can re-use the earlier immutable-snapshot response.
    await btn('完整检索').click();
    await btn('查看评分 #'+full.results.length).waitFor();
    const row=full.results.find(r=>r.direct===0&&r.via&&r.via.path==='shop/pricing.py');
    assert(row);
    await btn('查看评分 #'+row.rank).click();
    await proof(row.rank).getByText(/导入来源文件|来源文件导入本文件/).waitFor();
    await shot(page,'ranking-graph');
    await btn('查看依赖来源 shop/pricing.py').click();
    await page.waitForURL(/path=shop%2Fpricing.py/);
    await btn('下载源码').waitFor();
    await page.setViewportSize({width:390,height:844});
    await page.keyboard.press('Control+k');
    await btn('检索诊断').click();
    const expanded=await change('full',()=>input.fill('优惠'),'优惠');
    assert(expanded.results[0].terms.some(t=>t.expanded));
    await btn('查看评分 #1').click();
    await proof(1).getByText('词典扩展',{exact:true}).first().waitFor();
    await shot(page,'ranking-mobile');
    assert(await proof(1).evaluate(e=>e.getBoundingClientRect().right<=innerWidth&&e.scrollWidth<=e.clientWidth+1));
    await change('full',()=>input.fill('xyzImpossibleTokenQZX'),'xyzImpossibleTokenQZX');
    await modal.getByText(/没有匹配的片段/).waitFor();
    await change('full',()=>input.fill('refund_amount'),'refund_amount');
    await input.press('ArrowDown');
    assert(await btn('定位结果 #1').evaluate(el=>el===document.activeElement));
    await page.keyboard.press('Enter');
    await page.waitForURL(/path=shop%2Frefunds.py/);
    await page.setViewportSize({width:1280,height:820});
    await btn('使用指南').click();
    const popup=page.waitForEvent('popup');
    await modal.getByRole('link',{name:'查看检索实验报告',exact:true}).click();
    const report=await popup;
    await report.locator('#challenge').waitFor({timeout:7000});
    assert.equal(await report.evaluate(()=>window.opener),null);
    assert.equal(await report.locator('details.case').count(),36);
    await report.close();

    const offline=await browser.newContext({offline:true,javaScriptEnabled:false});
    const local=await offline.newPage();
    local.setDefaultTimeout(6000);
    const source=pathToFileURL(reportPath).href;
    local.on('request',r=>{if(r.url()!==source)errors.push(r.url())});
    local.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
    await local.goto(source);
    await local.getByRole('heading',{name:'检索消融对照',exact:true}).waitFor();
    assert.equal(await local.locator('script').count(),0);
    for(const [id,n] of [['v1',16],['challenge',20]]){
      assert.equal(await local.locator('#'+id+' details.case').count(),n);
    }
    const story=local.locator('#challenge details.case').filter({hasText:'片尾淡出'}).first();
    for(const width of [1280,390]){
      await local.setViewportSize({width,height:820});
      await local.evaluate(()=>window.scrollTo(0,0));
      await shot(local,'ranking-report-'+width);
      await story.locator('summary').click();
      await story.locator('.rankings').waitFor();
      assert.equal(await story.locator('.ranking').count(),3);
      assert((await story.innerText()).includes('mix/render.ts'));
      await story.evaluate(el=>el.scrollIntoView({block:'start'}));
      await shot(local,'ranking-case-'+width);
      await story.locator('summary').click();
    }
    assert.deepEqual(errors,[]);
    console.log('Chrome ranking: default -> exact -> no graph -> BM25 -> graph source; mobile dictionary, no results and keyboard jump; 36 offline cases with JS/network off passed.');
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
