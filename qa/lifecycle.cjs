const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const [url,out] = process.argv.slice(2);
  const token = fs.readFileSync(0,'utf8');
  const browser = await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:820}});
    const issues = [];
    page.setDefaultTimeout(8000);
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',res=>{
      if (!res.url().startsWith(url+'/') ||
          (res.status()>=400 && !(res.status()===401 && res.url().endsWith('/api/session')))) {
        issues.push([res.url(),res.status()]);
      }
    });
    const button = name=>page.getByRole('button',{name,exact:true});
    const modal = page.getByRole('dialog');
    const diagnosis = page.getByRole('region',{name:'任务诊断'});
    const shot = async name=>{
      await page.evaluate(()=>document.fonts.ready);
      const bytes = await page.screenshot({type:'jpeg',quality:85,path:path.join(out,name+'.jpg')});
      assert(bytes.length<500000);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth));
    };
    const read = async suffix=>{
      const res = await page.request.get(url+'/api/tasks'+suffix,{headers:{Authorization:'Bearer '+token}});
      assert.equal(res.status(),200);
      return res.json();
    };
    await page.goto(url);
    await page.getByLabel('访问密钥').fill(token);
    await button('登录').click();
    await diagnosis.getByText('provider_rate_limit').waitFor();
    await button('运行轨迹').click();
    await shot('task-failure');
    await button('重试任务').click();
    const consent = modal.getByRole('checkbox',{name:'确认远程重试'});
    assert.equal(await consent.isChecked(),false);
    assert.equal(await button('确认重试').isEnabled(),false);
    await consent.check();
    await button('暂不重试').click();
    assert.equal((await read('')).length,1);
    await button('重试任务').click();
    assert.equal(await consent.isChecked(),false);
    await consent.check();
    const wait = page.waitForRequest(r=>r.method()==='POST' && r.url().endsWith('/retry'));
    await button('确认重试').click();
    const retry = await wait;
    assert.deepEqual(retry.postDataJSON(),{confirm_remote:true});
    assert.match(retry.headers()['idempotency-key'],/^[A-Za-z0-9_.-]{8,96}$/);
    await button('查看原任务').waitFor();
    await button('取消任务').waitFor();
    const [child,parent] = await read('');
    assert.equal(parent.retry_id,child.id);
    assert.equal(child.retry_of,parent.id);
    assert.equal(child.usage.calls,0);
    assert.equal(child.status,'queued');
    await page.setViewportSize({width:390,height:844});
    await button('取消任务').click();
    const reason = modal.getByRole('textbox',{name:'取消原因'});
    assert.equal(await reason.getAttribute('maxlength'),'240');
    await reason.fill('验收条件调整，暂停本次变更');
    await shot('cancel-mobile');
    await button('确认取消').click();
    await diagnosis.getByText('cancelled',{exact:true}).waitFor();
    await button('运行轨迹').click();
    await page.getByText(/发起人已取消任务：验收条件调整/).waitFor();
    await shot('cancelled-mobile');
    await page.setViewportSize({width:1280,height:820});
    await shot('task-cancelled');
    await button('查看原任务').click();
    await diagnosis.getByText('provider_rate_limit').waitFor();
    assert.equal(await button('重试任务').count(),0);
    await button('查看重试任务').click();
    await diagnosis.getByText('cancelled',{exact:true}).waitFor();
    assert.equal(await button('取消任务').count(),0);
    assert.deepEqual((await read('/'+child.id+'/events')).map(e=>e.kind),['queued','cancelled']);
    assert.equal((await read('/'+parent.id)).status,'failed');
    assert.equal((await read('')).length,2);
    // Every remote attempt has a locally computed disclosure receipt. Even here, never
    // consume the newly queued task: the fixture worker ran exactly once before login.
    await button('新建任务').click();
    const prompt = modal.getByRole('textbox',{name:/任务描述/});
    await prompt.fill('为订单结算加入整数金额的优惠上限');
    await button('调整外发范围').click();
    const check = name=>modal.getByRole('checkbox',{name,exact:true});
    await check('排除目录 tests/').check();
    await check('排除文件 shop/receipts.py').check();
    await button('调整外发范围').click();
    const submit = button('提交远程任务');
    assert.equal(await submit.isEnabled(),false);
    const waiting = () => page.waitForResponse(r=>r.url().endsWith('/api/context/preview'));
    const preview = modal.getByRole('region',{name:'外发预览',exact:true});
    const sendPreview = async()=>{
      const response=waiting();
      await button('预览外发内容').click();
      const scope=await (await response).json();
      await preview.waitFor();
      return scope;
    };
    const first = await sendPreview();
    assert.equal(first.file_count,10);
    assert.deepEqual(first.excluded_paths,[
      'shop/receipts.py','tests/__init__.py','tests/test_checkout.py','tests/test_refunds.py'
    ]);
    assert.equal(first.inventory.length,6);
    assert(first.evidence.every(e=>first.inventory.includes(e.path)));
    assert.equal((await read('')).length,2);
    const consentScope = check('同意远程外发');
    await consentScope.check();
    assert(await submit.isEnabled());
    await prompt.fill('调整结算优惠上限，并在边界条件下检查整数金额。');
    await preview.waitFor({state:'hidden'});
    assert.equal(await submit.isEnabled(),false);
    const effective = await sendPreview();
    assert.notEqual(first.digest,effective.digest);
    assert.equal(await consentScope.isChecked(),false);
    await button('候选路径').click();
    const inventory = preview.getByRole('region',{name:'候选路径明细'});
    await inventory.getByText('shop/pricing.py',{exact:true}).waitFor();
    assert(!(await inventory.innerText()).includes('tests/'));
    await shot('context-preview');
    await button('已排除').click();
    await preview.getByText('shop/receipts.py',{exact:true}).waitFor();
    await page.setViewportSize({width:390,height:844});
    await button('规划片段').click();
    await shot('context-mobile');
    await consentScope.check();
    const queued = page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/api/tasks'));
    await submit.click();
    const response = await queued;
    assert.equal(response.status(),202);
    const body = response.request().postDataJSON();
    assert.equal(body.confirm_remote,true);
    assert.deepEqual(body.excluded_paths,effective.excluded_paths);
    assert.equal(body.context_digest,effective.digest);
    const newTask = await response.json();
    assert.equal(newTask.context_digest,effective.digest);
    assert.equal(newTask.usage.calls,0);
    await modal.waitFor({state:'hidden'});
    await button('查看外发范围').click();
    const receipt = modal.getByRole('region',{name:'任务外发清单'});
    await receipt.waitFor();
    await receipt.getByRole('button',{name:'已排除'}).click();
    await receipt.getByText('shop/receipts.py',{exact:true}).waitFor();
    await shot('context-receipt-mobile');
    await page.setViewportSize({width:1280,height:820});
    await receipt.getByRole('button',{name:'规划片段'}).click();
    await shot('context-receipt');
    assert.deepEqual(await read('/'+newTask.id+'/context'),effective);
    assert.equal((await read('')).length,3);
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'hidden'});
    console.log('Scope preview: directory + single file exclusions, consent invalidation, historical receipt, 390/1280 px passed.');
    assert.deepEqual(issues,[]);
    console.log('Chrome team lifecycle: synthetic 429 -> explicit consent -> queued attempt -> mobile cancellation -> trace and bidirectional links passed.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
