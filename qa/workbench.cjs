// Real installed Chrome, real API, disposable demo workspace. No model provider or route interception.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');

(async () => {
 const [url, out] = process.argv.slice(2);
 const browser = await chromium.launch({channel: process.env.QA_BROWSER || 'chrome', headless: true});
 try {
   const page = await browser.newPage({viewport:{width:1280,height:820}, acceptDownloads:true});
   page.setDefaultTimeout(10000);
   const failures = [];
   page.on('pageerror', err => failures.push(err.message));
   page.on('response', res => {if(res.status()>=400) failures.push([res.url(),res.status()])});
   const btn = name=>page.getByRole('button',{name,exact:true});
   const modal = page.getByRole('dialog');
   const save = async(name,file) => {
     const wait = page.waitForEvent('download');
     await btn(name).click();
     await (await wait).saveAs(path.join(out,file));
   };
   const screenshot = async name=>{
      const bytes=await page.screenshot({quality:86,type:'jpeg',path:path.join(out,name+'.jpg')});
      assert(bytes.length<500000);
      assert(await page.evaluate(()=> document.documentElement.scrollWidth===innerWidth));
   };
   await page.goto(url,{waitUntil:'networkidle'});
   await btn('评审变更').waitFor();
   await page.getByText('2 个文件变更').waitFor();
   await screenshot('workbench');
   await btn('使用指南').click();
   const reportLink = modal.getByRole('link',{name:'查看 Agent 验收报告', exact:true});
   const popup = page.waitForEvent('popup');
   await reportLink.click();
   const bench = await popup;
   await bench.locator('.matrix').waitFor({timeout:7500});
   assert.equal(await bench.locator('.matrix a').count(),30);
   assert.equal(await bench.locator('.oracle tbody tr').count(),5);
   assert.equal(await bench.evaluate(()=>window.opener===null),true);
   await bench.close();
   await page.keyboard.press('Escape');
   await modal.waitFor({state:'hidden'});
   await page.setViewportSize({width:390,height:844});
   await screenshot('mobile');
   await page.setViewportSize({width:1280,height:820});
   await btn('执行计划').click();
   await page.getByText(/沿结算调用链/).first().waitFor();
   await btn('代码上下文').click();
   await page.getByText('shop/pricing.py',{exact:false}).first().waitFor();
   await btn('影响分析').click();
   const impact = page.getByRole('region',{name:'影响分析结果'});
   await impact.waitFor();
   await btn('选择变更文件 shop/pricing.py').click();
   await btn('受影响文件').click();
   await btn('查看引用路径 shop/checkout.py').click();
   const chain=impact.getByRole('list',{name:'导入路径'});
   await chain.getByRole('button',{name:'打开源码 shop/pricing.py'}).waitFor();
   await screenshot('impact');
   await page.setViewportSize({width:390,height:844});
   await screenshot('impact-mobile');
   await page.setViewportSize({width:1280,height:820});
   await btn('选择变更文件 tests/test_checkout.py').click();
   await btn('直接依赖').click();
   await btn('查看依赖路径 shop/pricing.py').click();
   await btn('相关测试').click();
   await btn('打开测试源码 tests/test_checkout.py').waitFor();
   await btn('运行轨迹').click();
   await page.getByText('等待独立评审').waitFor();
   await screenshot('timeline');
   await btn('新建任务').click();
   await btn('开始回放').click();
   await modal.waitFor({state:'hidden'});
   await btn('评审变更').waitFor({timeout:30000});
   await btn('评审变更').click();
   await btn('切换为评审人').click();
   await modal.locator('textarea').fill('已核对门槛、退款状态和单次优惠上限。');
   await modal.getByRole('button',{name:'通过',exact:true}).click();
   const approval=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/review'));
   await btn('确认通过').click();
   const approved=await (await approval).json();
   assert.equal(approved.review.handoff_version,2);
   await btn('下载补丁').waitFor();
   await save('下载补丁','change.patch');
   await save('下载交付包','release.zip');
   const trusted = {task:approved.id,base:approved.review.base_revision,patch:approved.review.patch_sha256};
   const expected = 'python -I -S scripts/verify_handoff.py repomind-'+trusted.task+'-handoff.zip '+
      '--expect-task '+trusted.task+' --expect-base '+trusted.base+' --expect-patch '+trusted.patch;
   // Capture only the synthetic command, without touching the device clipboard.
   await page.evaluate(()=>{
     Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.qaCopy=text}}});
   });
   await btn('离线复核').click();
   const verification=page.getByRole('region',{name:'离线复核说明'});
   await verification.waitFor();
   assert.equal(await verification.locator('code').textContent(),expected);
   await btn('复制复核命令').click();
   await verification.getByText('已复制复核命令。',{exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>window.qaCopy),expected);
   for (const [width,height,suffix] of [[1280,820,''],[390,844,'-mobile']]) {
     await page.setViewportSize({width,height});
     await verification.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
     assert(await verification.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
     await screenshot('verification'+suffix);
   }
   await fs.writeFile(path.join(out,'review-anchors.json'),JSON.stringify(trusted));
   await page.setViewportSize({width:1280,height:820});
   await btn('离线复核').click();
   await page.keyboard.press('Control+k');
   await modal.getByRole('searchbox').fill('discount_for');
   await modal.getByRole('button').filter({hasText:'shop/pricing.py'}).first().click();
   await save('下载源码','base.zip');
   assert(page.url().includes('path=shop%2Fpricing.py'));
   await screenshot('code');
   await btn('影响分析').click();
   await impact.waitFor();
   await btn('查看引用路径 shop/checkout.py').click();
   await chain.getByRole('button',{name:'打开源码 shop/checkout.py'}).click();
   await page.waitForURL(/path=shop%2Fcheckout.py/);
   await btn('下载源码').waitFor();
   await page.reload({waitUntil:'networkidle'});
   await btn('快照对比').click();
   await btn('载入示例对比').click();
   const baseSelect = page.getByRole('combobox',{name:'基准快照'});
   const headSelect = page.getByRole('combobox',{name:'目标快照'});
   await btn('查看变更 shop/pricing.py').waitFor();
   const baseId=await baseSelect.inputValue();
   const headId=await headSelect.inputValue();
   assert.notEqual(baseId,headId);
   await btn('查看变更 shop/pricing.py').click();
   await page.getByText(/from shop.promotion import|shop\.promotion/).first().waitFor();
   await screenshot('comparison');
   await page.setViewportSize({width:390,height:844});
   await screenshot('comparison-mobile');
   await page.setViewportSize({width:1280,height:820});
   await btn('重命名').click();
   await btn('查看变更 tests/test_refund_policy.py').click();
   await btn('交换快照').click();
   await btn('查看变更 tests/test_refunds.py').waitFor();
   assert.equal(await baseSelect.inputValue(),headId);
   await btn('交换快照').click();
   await btn('全部').click();
   await btn('查看变更 shop/promotion.py').waitFor();
   await btn('影响对比').click();
   await page.getByRole('region',{name:'基准影响'}).waitFor();
   await page.getByRole('region',{name:'目标影响'}).waitFor();
   await screenshot('comparison-impact');
   await btn('候选测试').click();
   const testList=page.getByRole('region',{name:'候选测试文件'});
   await testList.waitFor();
   assert((await testList.innerText()).includes('test_refund_policy.py'));
   await save('下载对比报告','comparison.zip');
   await btn('变更文件').click();
   await btn('查看变更 tests/__init__.py').click();
   // Wait for the chosen deep link and its file drawer, not just click dispatch.
   await page.waitForURL(/path=tests%2F__init__.py/);
   await btn('基准源码').waitFor();
   await page.reload({waitUntil:'networkidle'});
   await btn('基准源码').click();
   await page.waitForURL(/path=tests%2F__init__.py/);
   assert.equal(new URLSearchParams(new URL(page.url()).hash.slice(1)).get('repo'),baseId);
   await btn('导入仓库').click();
   await page.locator('input[type=file]').setInputFiles(path.join(out,'base.zip'));
   await modal.locator('input:not([type=file])').fill('QA Shop');
   await btn('导入并索引').click();
   await modal.waitFor({state:'hidden'});
   await page.getByText('QA Shop',{exact:true}).first().waitFor();
   assert.deepEqual(failures,[]);
   await fs.writeFile(path.join(out,'browser.json'),JSON.stringify({
     chrome:browser.version(), scenarios:['desktop','mobile','plan','evidence','trace','replay',
       'review','patch','handoff','search','source','snapshot','upload','task-impact','impact-mobile','test-candidates','file-impact','chain-source',
       'compare-fixture','compare-mobile','swap-rename','dual-impact','comparison-tests',
       'comparison-report','deleted-deeplink','offline-verify','verification-mobile'], failures
   },null,2));
   console.log('Browser QA: 27 actions + offline benchmark popup, no console exceptions or HTTP failures.');
 } finally {
   await browser.close();
 }
})().catch(err=>{console.error(err); process.exitCode=1});
