const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const [url,out] = process.argv.slice(2);
  const origin = new URL(url);
  assert.equal(origin.hostname,'127.0.0.1');
  assert.equal(origin.protocol,'http:');
  assert.equal(origin.origin,url);
  const token = fs.readFileSync(0,'utf8');
  const desktop = {width:1280,height:820};
  const mobile = {width:390,height:844};
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({viewport:desktop,serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    const issues = [];
    await page.context().route('**/*',route=>{
      const target = new URL(route.request().url());
      if (target.origin===url) return route.continue();
      issues.push('blocked external traffic: '+target.origin);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',res=>{
      if (res.status()>=400 && !(res.status()===401 && res.url()===url+'/api/session')) {
        issues.push([new URL(res.url()).pathname,res.status()]);
      }
    });
    const read = async suffix=>{
      const response = await page.request.get(url+'/api/tasks'+suffix,{
        headers:{Authorization:'Bearer '+token},maxRedirects:0,
      });
      assert.equal(response.status(),200);
      return response.json();
    };
    const modal = page.getByRole('dialog');
    const button = name=>page.getByRole('button',{name,exact:true});
    const check = name=>modal.getByRole('checkbox',{name,exact:true});
    const region = name=>modal.getByRole('region',{name,exact:true});
    const pin = file=>button('固定文件 '+file);
    const selected = async (file,on)=>{
      assert.equal(await pin(file).getAttribute('aria-pressed'),String(on),file);
    };
    const submit = button('提交远程任务');
    const scope = button('调整外发范围');
    const preview = region('外发预览');
    const pins = region('固定关注文件');
    const consent = check('同意远程外发');
    const receipt = region('任务外发清单');
    const a = 'shop/receipts.py', b = 'tests/test_refunds.py', other = 'shop/checkout.py';
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.scrollIntoViewIfNeeded();
      const fits = await modal.evaluate(dialog=>{
        const box = dialog.getBoundingClientRect();
        return document.documentElement.scrollWidth<=innerWidth &&
          box.left>=-1 && box.right<=innerWidth+1 && dialog.scrollWidth<=dialog.clientWidth+1;
      });
      assert(fits,'horizontal overflow in '+name);
      assert(await focus.evaluate(el=>{
        const box = el.getBoundingClientRect();
        return box.left>=0 && box.right<=innerWidth && box.top>=0 && box.bottom<=innerHeight;
      }),'clipped content in '+name);
      const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'pins-'+name+'.jpg'),bytes);
    };
    const post = async (endpoint,trigger,status)=>{
      const done = page.waitForResponse(r=>r.request().method()==='POST' && r.url()===url+endpoint);
      await trigger.click();
      const response = await done;
      assert.equal(response.status(),status,endpoint);
      return [response.request().postDataJSON(),await response.json()];
    };
    const showPins = async expected=>{
      if (!expected.length) {
        assert.equal(await pins.count(),0);
        return;
      }
      await pins.waitFor();
      for (const file of expected) {
        await pins.getByText(file,{exact:true}).waitFor();
      }
    };
    const checkWindow = async (data, file)=>{
      const toggle = pins.getByRole('button',{name:'查看固定窗口 '+file,exact:true});
      const window = pins.getByRole('region',{name:'固定窗口 '+file,exact:true});
      const exact = data.pinned_windows.find(w=>w.path===file);
      assert(exact.text.length && !exact.truncated && exact.start===1);
      await toggle.click();
      assert.equal(await toggle.getAttribute('aria-expanded'),'true');
      assert.equal(await window.locator('pre').textContent(),exact.text);
      await toggle.click();
      assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    };
    const sendPreview = async expected=>{
      const [request,data] = await post('/api/context/preview',button('预览外发内容'),200);
      assert.equal(data.file_count,10);
      assert.deepEqual(data.excluded_paths,[]);
      assert.deepEqual(request.pinned_paths,expected.length?expected:undefined);
      assert.deepEqual(data.pinned_paths,request.pinned_paths);
      assert.equal('pinned_windows' in request,false);
      assert.deepEqual(data.pinned_windows?.map(w=>w.path),data.pinned_paths);
      for (const file of expected) {
        assert(data.inventory.includes(file));
        assert(data.evidence.some(e=>e.path===file));
      }
      await preview.waitFor();
      await showPins(expected);
      assert.equal(await consent.isChecked(),false);
      assert(await submit.isDisabled());
      return data;
    };
    const changeAfterConsent = async file=>{
      await consent.check();
      assert(await submit.isEnabled());
      await scope.click();
      await pin(file).click();
      await selected(file,true);
      await scope.click();
      await preview.waitFor({state:'hidden'});
      assert(await submit.isDisabled());
    };

    await page.goto(url);
    await page.getByLabel('访问密钥').fill(token);
    await button('登录').click();
    await button('新建任务').first().click();
    await modal.getByRole('textbox',{name:/任务描述/}).fill('为订单结算加入整数金额的优惠上限');
    await scope.click();
    await selected(a,false);
    await pin(a).click();
    await selected(a,true);
    await pin(a).click();
    await selected(a,false);
    await pin(a).click();
    await pin(b).click();
    assert(await pin(other).isDisabled());
    const picked = modal.getByRole('group',{name:'当前固定文件'});
    await shot('selection-desktop',picked);
    await page.setViewportSize(mobile);
    await shot('selection-mobile',picked);
    await page.setViewportSize(desktop);

    // Directory and single-file exclusions must revoke exactly the intersecting pins.
    await check('排除目录 tests/').check();
    await selected(a,true);
    await selected(b,false);
    assert(await pin(b).isDisabled());
    assert(await pin(other).isEnabled());
    await check('排除文件 '+a).check();
    await selected(a,false);
    assert(await pin(a).isDisabled());
    await button('清空排除').click();
    for (const file of [a,b]) {
      await selected(file,false);
      await pin(file).click();
    }
    await button('清空固定').click();
    await selected(a,false);
    await selected(b,false);
    await scope.click();

    // Only pins change across these previews: both the digest and consent must change.
    const zero = await sendPreview([]);
    await changeAfterConsent(b);
    const one = await sendPreview([b]);
    await page.setViewportSize(mobile);
    await changeAfterConsent(a);
    const effective = await sendPreview([a,b]);
    assert.equal(new Set([zero.digest,one.digest,effective.digest]).size,3);
    assert.deepEqual(await read(''),[]);
    await checkWindow(effective,a);
    await shot('mobile',pins);
    await page.setViewportSize(desktop);
    await shot('desktop',pins);
    await consent.check();
    const [request,task] = await post('/api/tasks',submit,202);
    assert.equal(request.confirm_remote,true);
    assert.equal('pinned_windows' in request,false);
    assert.deepEqual(request.pinned_paths,effective.pinned_paths);
    assert.equal(request.context_digest,effective.digest);
    assert.equal(task.context_digest,effective.digest);
    assert.equal(task.status,'queued');
    assert.equal(task.usage.calls,0);
    await modal.waitFor({state:'hidden'});
    await page.setViewportSize(mobile);
    await button('查看外发范围').click();
    await receipt.waitFor();
    await showPins([a,b]);
    await shot('history-mobile',pins);
    await page.setViewportSize(desktop);
    await checkWindow(effective,b);
    await shot('history-desktop',pins);
    assert.deepEqual(await read('/'+task.id+'/context'),effective);
    assert.deepEqual((await read('')).map(t=>[t.id,t.status,t.usage.calls]),[[task.id,'queued',0]]);
    assert.deepEqual(issues,[]);
    console.log('Chrome pins: cap, exclusions, clear, consent resets, 3 previews, queued task and receipt, 390/1280 px passed. No worker or provider.');
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
