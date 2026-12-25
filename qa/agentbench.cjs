// Run with no JavaScript or network against the actual exported files.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright-core');

(async()=>{
  const [report, out] = process.argv.slice(2);
  const json = JSON.parse(await fs.readFile(report.replace(/\.html$/,'.json'),'utf8'));
  const browser = await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
  const source = pathToFileURL(path.resolve(report)).href;
  try {
    await fs.mkdir(out,{recursive:true});
    for(const width of [1280,390]){
      const ctx = await browser.newContext({offline:true,javaScriptEnabled:false,viewport:{width,height:820}});
      const page = await ctx.newPage();
      page.setDefaultTimeout(5000);
      const issues = [];
      page.on('request', r=>{if(r.url().split('#')[0]!==source) issues.push(r.url())});
      page.on('console', msg=>{if(msg.type()==='error') issues.push(msg.text())});
      await page.goto(source);
      assert.equal(await page.locator('script,link,img,iframe,form,object').count(),0);
      assert.equal(await page.locator('table.matrix tbody tr').count(),json.summary.cases);
      assert.equal(await page.locator('.matrix a').count(),json.summary.runs);
      assert.equal(await page.locator('details.trace').count(),json.summary.cases);
      assert.equal(await page.locator('table.oracle').count(),json.summary.semantic_misses===null ? 0 : 1);
      const anchors = await page.locator('.matrix a').evaluateAll(nodes=>
          nodes.filter(n=>!n.hash || !document.getElementById(n.hash.substring(1))).length);
      assert.equal(anchors,0);
      const screenshot=async name=>{
        assert(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth));
        const filename = [json.adapter,name,width].join('-')+'.jpg';
        const data = await page.screenshot({type:'jpeg',quality:86,path:path.join(out,filename)});
        assert(data.length<500000);
      };
      await screenshot('overview');
      const target = '#run-01-03';
      await page.locator('.matrix a[href="'+target+'"]').click();
      await page.locator(target).waitFor({state:'visible'});
      assert(page.url().endsWith(target));
      await screenshot('evidence');
      assert.deepEqual(issues,[]);
      await ctx.close();
    }
    console.log('Offline '+json.adapter+': 1280/390 px, '+json.summary.runs+' anchors, native details, CSP and request isolation OK.');
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});
