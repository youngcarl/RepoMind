// Disposable local team instance, seeded via a fixed HTTP transport.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

(async()=>{
  const [url,out]=process.argv.slice(2);
  const {token,base,task,target}=JSON.parse(fs.readFileSync(0,'utf8'));
  const errors=[];
  const browser=await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1280,height:820}});
    const writes=[];
    page.setDefaultTimeout(6500);
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{
      if (r.method()==='POST') writes.push(new URL(r.url()).pathname);
    });
    page.on('response',r=>{
      if (!r.url().startsWith(url+'/')||(r.status()>=400 && !(r.url().endsWith('/api/session')&&r.status()===401))) errors.push([r.url(),r.status()]);
    });
    const btn=name=>page.getByRole('button',{name,exact:true});
    const modal=page.getByRole('dialog');
    const shot=async name=>{
      const bytes=await page.screenshot({type:'jpeg',quality:86,path:path.join(out,name+'.jpg')});
      assert(bytes.length<500000);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth),'overflow: '+name);
    };
    const browse=async()=>{await btn('浏览新快照').click();await btn('快照关系').waitFor()};
    const flow=page.getByRole('region',{name:'快照关系',exact:true});
    await page.goto(url);
    const login=async()=>{
      await page.getByLabel('访问密钥').fill(token);
      await btn('登录').click();
    };
    await login();
    await btn('生成新快照').click();
    await btn('确认生成').waitFor();
    await shot('snapshot-confirm');
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'hidden'});
    assert.deepEqual(writes,[]);
    await btn('生成新快照').click();
    const created=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/snapshot'));
    await btn('确认生成').click();
    const response=await created;
    assert.equal(response.status(),201);
    const info=await response.json();
    const link=info.derivation;
    assert.equal(link.base_id,base);
    assert.equal(link.task_id,task);
    assert.equal(info.repo.sample,false);
    assert.deepEqual(link.changed_paths,[target]);
    await btn('对比生成结果').click();
    await btn('查看变更 '+target).waitFor();
    assert(page.url().includes(link.base_id)&&page.url().includes(link.head_id));
    await page.goBack();
    await btn('浏览新快照').waitFor();
    await page.reload();
    await login();
    await btn('新建后续任务').click();
    await modal.getByRole('textbox',{name:/任务描述/}).fill('核对本次变更后的边界值并补齐测试');
    assert(await btn('提交远程任务').isDisabled());
    const preview=page.waitForResponse(r=>r.url().endsWith('/api/context/preview'));
    await btn('预览外发内容').click();
    const receipt=await (await preview).json();
    assert.equal(receipt.revision,link.head_revision);
    assert(await btn('提交远程任务').isDisabled());
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'hidden'});
    await browse();
    await btn('快照关系').click();
    const source='查看源任务 #'+task.slice(0,8);
    await btn(source).waitFor();
    assert(page.url().includes(link.head_id));
    await shot('snapshot-lineage');
    await page.setViewportSize({width:390,height:844});
    await page.reload();
    await login();
    await btn(source).waitFor();
    await flow.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await shot('snapshot-mobile');
    await btn('浏览快照 '+link.base_name).click();
    await page.waitForURL(u=>u.hash.includes(link.base_id));
    if(await btn('快照关系').getAttribute('aria-expanded')!=='true')await btn('快照关系').click();
    await btn('浏览快照 '+link.head_name).waitFor();
    await btn(source).click();
    await page.waitForURL(u=>u.hash.includes(task));
    await btn('对比生成结果').waitFor();
    assert.equal(await btn('生成新快照').count(),0);
    await page.goBack();
    await btn('浏览快照 '+link.head_name).waitFor();
    assert.deepEqual(writes,['/api/tasks/'+task+'/snapshot','/api/context/preview']);
    assert.deepEqual(errors,[]);
    console.log('Chrome snapshots: cancel, create, compare, new scope preview, parent/child, source task, history and both viewports passed.');
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
