// Disposable local app only; no production telemetry, no requests to a model.
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');

(async()=>{
 const [url,out]=process.argv.slice(2);
 const key=fs.readFileSync(0,'utf8');
 const browser=await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
 const errors=[];
 try {
   const page=await browser.newPage({viewport:{width:1280,height:820},acceptDownloads:true});
   page.setDefaultTimeout(7000);
   page.on('pageerror',e=>errors.push(e.message));
   page.on('response',r=>{
      if(!r.url().startsWith(url+'/') || (r.status()>=400 && !(r.status()===401 && r.url().endsWith('/api/session')))){
         errors.push([r.url(),r.status()]);
      }
   });
   const button=name=>page.getByRole('button',{name,exact:true});
   const region=name=>page.getByRole('region',{name,exact:true});
   const shot=async(view,name)=>{
     assert(await view.evaluate(()=>document.documentElement.scrollWidth===innerWidth),'Overflow: '+name);
     const bytes=await view.screenshot({type:'jpeg',quality:86,path:path.join(out,name+'.jpg')});
     assert(bytes.length<500000);
   };
   await page.goto(url);
   await page.getByLabel('访问密钥').fill(key);
   await button('登录').click();
   await button('运行观测').click();
   await page.getByRole('heading',{name:'运行观测',exact:true}).waitFor();
   await region('任务趋势').waitFor();
   const waitCount=async n=>page.locator('.ops-totals dd').first().filter({hasText:new RegExp('^'+n+'$')}).waitFor();
   await waitCount(32);
   for (const section of ['状态分布','阶段耗时','调用与用量','失败诊断','近期失败任务']) await region(section).waitFor();
   const stats=await (await page.request.get(url+'/api/insights',{headers:{Authorization:'Bearer '+key}})).json();
   assert.equal(stats.total,32);
   assert.equal(stats.failures.length,12);
   await shot(page,'insights');
   await button('仅当前仓库').click();
   await waitCount(8);
   await button('当前工作区').click();
   await waitCount(32);
   await button('24 小时').click();
   await waitCount(8);
   await button('30 天').click();
   await waitCount(32);
   await button('示例回放').click();
   await page.getByText('暂无样本',{exact:true}).waitFor();
   await button('远程任务').click();
   await waitCount(32);
   await button('7 天').click();
   await button('刷新观测').click();
   await region('任务趋势').waitFor();
   await page.setViewportSize({width:390,height:844});
   await shot(page,'insights-mobile');
   await region('阶段耗时').scrollIntoViewIfNeeded();
   await shot(page,'insights-latency-mobile');
   await page.setViewportSize({width:1280,height:820});
   const saving=page.waitForEvent('download');
   await button('导出观测报告').click();
   const file=await saving;
   const filename=file.suggestedFilename();
   assert.equal(filename,'repomind-insights-remote-7d.html');
   await file.saveAs(path.join(out,filename));
   const html=fs.readFileSync(path.join(out,filename),'utf8');
   for(const needle of [key,'Test-only','fixture-only','fixture.invalid','<script',...stats.failures.flatMap(x=>[x.task_id,x.repo_id])]){
      assert(!html.includes(needle),'download must omit private fields');
   }
   const row=stats.failures.find(x=>x.repo_id!==stats.failures[0].repo_id);
   await button('查看失败任务 #'+row.task_id.slice(0,8)).click();
   await page.waitForURL(u=>u.hash.includes(row.task_id)&&u.hash.includes(row.repo_id));
   await region('任务诊断').getByText(row.code,{exact:true}).waitFor();

   const offline=await browser.newContext({offline:true,javaScriptEnabled:false});
   const report=await offline.newPage();
   const source=pathToFileURL(path.join(out,filename)).href;
   report.on('request',r=>{if(r.url()!==source)errors.push('unexpected file request')});
   report.on('console',m=>{if(m.type()==='error') errors.push(m.text())});
   await report.goto(source);
   for(const width of [1280,390]){
     await report.setViewportSize({width,height:820});
     await report.getByRole('heading',{name:'运行观测报告',exact:true}).waitFor({timeout:5000});
     assert.equal(await report.locator('#trend .bucket').count(),7);
     assert.equal(await report.locator('#latency tbody tr').count(),5);
     for (const cls of ['sent','fail']) {
        const heights=await report.locator('.bucket i.'+cls).evaluateAll(els=>els.map(el=>el.getBoundingClientRect().height));
        assert.equal(heights.filter(h=>h>0).length,5,JSON.stringify({width,cls,heights}));
     }
     await shot(report,'insights-report-'+width);
   }
   assert.deepEqual(errors,[]);
   console.log('Chrome insights: 32 synthetic attempts, repo + time + mode filters, cross-repo failure, redacted HTML, 7 bins, no scripts/network, both viewports passed.');
 } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
