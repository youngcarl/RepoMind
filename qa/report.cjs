// Verify the exported, self-contained report renders with no server, JS or network.
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright-core');

(async()=>{
  const dir=process.argv[2];
  const browser=await chromium.launch({channel:process.env.QA_BROWSER || 'chrome',headless:true});
  try {
    const context=await browser.newContext({offline:true,javaScriptEnabled:false});
    const page=await context.newPage();
    const source=pathToFileURL(path.join(dir,'REPORT.html')).href;
    const other=[];
    page.on('request',r=>{if(r.url()!==source) other.push(r.url())});
    await page.goto(source);
    for(const width of [1200,390]){
      await page.setViewportSize({width,height:820});
      const text=await page.locator('body').innerText();
      for(const term of ['orbit-shop-v2','shop/pricing.py','tests/test_refund_policy.py']) {
        assert(text.includes(term),'report missing '+term);
      }
      assert(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth));
      const image=await page.screenshot({quality:84,type:'jpeg',path:path.join(dir,'report-'+width+'.jpg')});
      assert(image.length<500000);
    }
    assert.deepEqual(other,[]);
    console.log('Offline report: desktop and mobile; no script, no additional requests.');
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});
