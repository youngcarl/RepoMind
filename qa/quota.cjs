const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');

(async () => {
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const input = readline.createInterface({input:process.stdin});
  const messages = input[Symbol.asyncIterator]();
  const tokens = JSON.parse((await messages.next()).value);
  const desktop = {width:1280,height:820};
  const mobile = {width:390,height:844};
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({viewport:desktop,serviceWorkers:'block'});
    page.setDefaultTimeout(8500);
    const issues = [];
    await page.context().route('**/*',route=>{
      const target = new URL(route.request().url());
      if (target.origin===url) return route.continue();
      issues.push('unexpected origin: '+target.origin);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',r=>{
      const name = new URL(r.url()).pathname;
      if (r.status()===401 && name==='/api/session') return;
      if (r.status()===429 && (name==='/api/tasks'||name.endsWith('/retry'))) return;
      if (r.status()>=400) issues.push([name,r.status()]);
    });
    const request = async (endpoint,who='owner',data=null,status=200,key=null)=>{
      const headers = {Authorization:'Bearer '+tokens[who]};
      if (key) headers['Idempotency-Key']=key;
      const response = await page.request.fetch(url+'/api/'+endpoint,{
        method:data?'POST':'GET',headers,maxRedirects:0,...(data?{data}:{}),
      });
      assert.equal(response.status(),status,endpoint);
      return response.json();
    };
    const button = name=>page.getByRole('button',{name,exact:true});
    const region = name=>page.getByRole('region',{name,exact:true});
    const modal = page.getByRole('dialog');
    const badge = button('今日请求额度');
    const panel = region('工作区请求额度');
    const diagnosis = region('任务诊断');
    const consent = modal.getByRole('checkbox',{name:'同意远程外发'});
    const close = async()=>{
      await page.keyboard.press('Escape');
      await modal.waitFor({state:'hidden'});
    };
    const shot = async (name,focus)=>{
      await page.evaluate(()=>document.fonts.ready);
      await focus.scrollIntoViewIfNeeded();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
      assert(await focus.evaluate(el=>{
        const box = el.getBoundingClientRect();
        return box.left>=0 && box.right<=innerWidth && el.scrollWidth<=el.clientWidth+1 &&
          box.top<innerHeight && box.bottom>0;
      }),name);
      const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
      assert(bytes.length<500000);
      fs.writeFileSync(path.join(out,'quota-'+name+'.jpg'),bytes);
    };
    const action = async (endpoint,trigger,status,method='POST')=>{
      const result = page.waitForResponse(r=>r.request().method()===method && r.url()===url+'/api/'+endpoint);
      await trigger.click();
      const response = await result;
      assert.equal(response.status(),status,endpoint);
      if (status===429) {
        const retryAfter = Number(response.headers()['retry-after']);
        assert(Number.isInteger(retryAfter) && retryAfter>=1 && retryAfter<=86400);
        await modal.getByRole('alert').filter({hasText:'额度已用尽'}).waitFor();
      }
      return response;
    };
    const checkQuota = async used=>{
      const current = await request('quota');
      assert.match(current.day,/^\d{4}-\d{2}-\d{2}$/);
      assert.equal(Date.parse(current.reset_at),Date.parse(current.day+'T00:00:00Z')+86400000);
      assert.deepEqual([current.limit,current.used,current.remaining,current.exhausted],[1,used,1-used,used===1]);
      assert.deepEqual(await request('quota','reviewer'),current);
      const other = await request('quota','other');
      assert.deepEqual([other.limit,other.used,other.remaining,other.exhausted],[5,0,5,false]);
      assert.deepEqual(await request('tasks','other'),[]);
      return current;
    };
    const panelState = async used=>{
      await panel.getByText('已登记 '+used+' / 1 次',{exact:true}).waitFor();
      await panel.getByText('剩余 '+(1-used)+' 次',{exact:true}).waitFor();
      await panel.getByText(used?'今日额度已用尽':'剩余次数不足',{exact:!!used}).waitFor();
    };
    const refresh = async used=>{
      const expected = await checkQuota(used);
      const response = await action('quota',button('刷新请求额度'),200,'GET');
      assert.deepEqual(await response.json(),expected);
      await panelState(used);
    };
    const compose = async used=>{
      if (page.viewportSize().width<=900) await button('切换侧栏').click();
      await button('新建任务').first().click();
      await panelState(used);
      await modal.getByRole('textbox',{name:/任务描述/}).fill('核对订单金额，确保优惠不超过订单总额。');
      const preview = await action('context/preview',button('预览外发内容'),200);
      await region('外发预览').waitFor();
      await consent.check();
      return preview.json();
    };
    await page.goto(url);
    await page.getByLabel('访问密钥').fill(tokens.owner);
    await button('登录').click();
    await badge.click();
    await refresh(0);
    await shot('remaining-desktop',panel);
    await close();
    const initial = await compose(0);
    const submit = button('提交远程任务');
    const response = await action('tasks',submit,202);
    const first = await response.json();
    assert.equal(first.status,'queued');
    assert.equal(first.context_digest,initial.digest);
    const body = response.request().postDataJSON();
    const key = response.request().headers()['idempotency-key'];
    assert(key);
    await modal.waitFor({state:'hidden'});
    // Reserve another cancellable job, not another call. Neither queue entry spends quota.
    const pending = await request('tasks','owner',body,202,'quota-pending-job');
    assert.notEqual(first.id,pending.id);
    await checkQuota(0);
    process.stdout.write('queued\n');
    assert.equal((await messages.next()).value,'processed');
    const target = 'tasks/'+first.id;
    const failed = await request(target);
    assert.equal(failed.status,'failed');
    assert.equal(failed.diagnosis.code,'workspace_quota');
    assert.equal(failed.usage.calls,1);
    await diagnosis.getByText('workspace_quota',{exact:true}).waitFor();
    await shot('diagnosis-desktop',diagnosis);
    await badge.click();
    await refresh(1);
    await shot('exhausted-desktop',panel);
    await page.setViewportSize(mobile);
    await shot('exhausted-mobile',panel);
    await close();
    await button('重试任务').click();
    await panelState(1);
    await modal.getByRole('checkbox',{name:'确认远程重试'}).check();
    await action(target+'/retry',button('确认重试'),429);
    await button('返回任务').waitFor();
    await shot('retry-mobile',modal.getByRole('alert'));
    await close();
    const again = await compose(1);
    assert.deepEqual(again,initial);
    await action('tasks',submit,429);
    await region('外发预览').waitFor();
    assert(await consent.isChecked());
    await refresh(1);
    await shot('preview-mobile',panel);
    await shot('rejected-mobile',modal.getByRole('alert'));
    await close();
    // Refused new attempts cannot hide the original receipt or block local operations.
    assert.equal((await request('tasks','owner',body,202,key)).id,first.id);
    assert.deepEqual(await request(target+'/context'),initial);
    const cancelled = await request('tasks/'+pending.id+'/cancel','owner',{reason:'撤回排队请求'});
    assert.equal(cancelled.status,'cancelled');
    assert.equal(cancelled.usage.calls,0);
    assert.equal((await request('tasks')).length,2);
    await checkQuota(1);
    assert.deepEqual(issues,[]);
  } finally {
    input.close();
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
