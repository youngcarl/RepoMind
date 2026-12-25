// Browser-only assessment: inspect the actual displayed patch and the frozen verdict.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const verdict = {approve:'放行',reject:'退回'};
const stage = {planning:'规划',edit:'编辑',repair:'修正'};
const grade = {full:'完整覆盖',partial:'部分覆盖',none:'未覆盖'};
const button = (root,name)=>root.getByRole('button',{name,exact:true});
const compact = text=>text.replace(/\s/g,'');

async function run(browser,url,out,cases,token,screen,viewport) {
  const page = await browser.newPage({viewport,serviceWorkers:'block'});
  page.setDefaultTimeout(5500);
  const issues = [], loads = [];
  await page.context().route('**/*',route=>{
    const req = route.request(), u = new URL(req.url());
    if (u.origin===url && req.method()==='GET') {
      loads.push(u.pathname);
      return route.continue();
    }
    issues.push([req.method(),u.pathname]);
    return route.abort('blockedbyclient');
  });
  page.on('response',r=>{
    if (r.status()>=400 && !(token && r.status()===401 && r.url()===url+'/api/session')) {
      issues.push([new URL(r.url()).pathname,r.status()]);
    }
  });
  page.on('websocket',()=>issues.push('unexpected socket'));
  page.on('pageerror',err=>issues.push(err.message));
  const enter = button(page,'评审挑战');
  const guide = button(page,'使用指南');
  const start = button(page,'开始评审挑战');
  const modal = page.getByRole('dialog',{name:'评审挑战',exact:true});
  const action = name=>button(modal,name);
  const question = n=>action('第 '+n+' 题');
  const region = name=>modal.getByRole('region',{name,exact:true});
  const result = region('评审结果');
  const width = async (node,label)=>{
    const fits = await node.evaluate(el=>{
      const box = el.getBoundingClientRect();
      return document.documentElement.scrollWidth<=innerWidth && box.left>=-1 &&
        box.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
    });
    assert(fits,label+' overflows in '+screen);
  };
  const shot = async (label,node)=>{
    await page.evaluate(()=>document.fonts.ready);
    await node.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await width(node,label);
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'decision-'+label+'-'+screen+'.jpg'),bytes);
  };
  const score = async (done,right)=>{
    // The accessible dialog shell opens before the lazily imported score portal.
    await modal.locator('.lab-score strong').waitFor();
    const text = compact(await modal.innerText());
    assert(text.includes(done===cases.length?'挑战完成':'已答'+done),'completion count');
    assert(text.includes('答对'+right+'/'+cases.length),'correct count');
  };
  const patch = async (entry,index)=>{
    const name = index?'对照补丁':'候选补丁';
    const block = region(name);
    await block.waitFor();
    await width(modal,entry.slug);
    await width(block,name);
    assert.equal(await block.locator('.file-path').innerText(),entry.target);
    const lines = entry.choices[index].patch.split('\n').slice(2);
    for (const [kind,sign] of [['add','+'],['remove','-']]) {
      const actual = await block.locator('.row.'+kind+' code').allTextContents();
      assert.deepEqual(actual,lines.filter(s=>s.startsWith(sign)).map(s=>s.slice(1)),entry.slug);
    }
  };
  const blind = async i=>{
    const entry = cases[i];
    assert.equal(await question(i+1).getAttribute('aria-pressed'),'true');
    await patch(entry,0);
    const text = compact(await modal.innerText());
    assert(text.replaceAll('`','').includes(compact(entry.prompt).replaceAll('`','')));
    for (const hint of [entry.lesson,entry.example,'隐藏测试','运行轨迹','需求引用','参考评审：','对照补丁']) {
      assert(!text.includes(compact(hint)),'answer leaked before vote: '+hint);
    }
    assert.equal(await result.count(),0);
    for (const name of Object.values(verdict)) assert(await action(name).isEnabled());
  };
  const reveal = async (entry,index,answer,correct)=>{
    const choice = entry.choices[index];
    await result.waitFor();
    await patch(entry,index);
    await width(result,entry.slug);
    assert.equal(await action(index?'对照补丁':'候选补丁').getAttribute('aria-pressed'),'true');
    for (const name of Object.values(verdict)) assert.equal(await action(name).count(),0);
    const text = compact(await result.innerText());
    for (const expected of ['候选补丁 · '+(correct?'判断正确':'判断有误'),'你的选择：'+answer,
      (index?'对照补丁':'候选补丁')+' · 容器实测',
      '参考评审：'+verdict[choice.decision],entry.lesson,entry.example,
      '可见测试'+(choice.visible-choice.visible_failed)+'/'+choice.visible+'通过',
      '隐藏测试'+(choice.hidden-choice.hidden_failed)+'/'+choice.hidden+'通过']) {
      assert(text.includes(compact(expected)),entry.slug+': '+expected);
    }
    const open = async label=>{
      const node = result.locator('details').filter({hasText:label});
      await node.locator('summary').click();
      await width(node,label);
      return node;
    };
    if (entry===cases[0] && !index) await shot('assessment',result);
    const trace = await open('运行轨迹');
    const flow = compact(await trace.innerText());
    assert(flow.includes(choice.patch_sha256));
    if (choice.diagnostic) {
      assert(flow.includes(compact(choice.diagnostic)));
      assert(flow.includes('首次编辑：'+compact(choice.rejected_edit)));
      if (entry===cases[0]) await shot('repair',trace);
    } else assert(!flow.includes('语法诊断'));
    const refs = await open('需求引用');
    const evidence = compact(await refs.innerText());
    assert(evidence.includes(entry.target) && evidence.includes(entry.symbol));
    assert.equal(evidence.includes('规划片段未覆盖该符号'),choice.stages[0].coverage==='none');
    assert(evidence.includes('涉及区块'+choice.hunks.map(n=>'#'+n).join('、')));
    for (const step of choice.stages) {
      const key = stage[step.stage]+'#'+step.seq;
      assert(flow.replace(/,/g,'').includes(key+'源码片段'+step.characters+'字符'),key);
      assert(evidence.includes(key+grade[step.coverage]),entry.slug+' '+key);
    }
    if (entry===cases.at(-1) && !index) await shot('coverage',refs);
  };

  try {
    await page.goto(url,{waitUntil:'networkidle'});
    if (token) {
      await page.getByLabel('访问密钥').fill(token);
      await button(page,'登录').click();
      await guide.waitFor();
      assert.equal(await enter.count(),0);
      await guide.click();
      await page.getByRole('dialog',{name:'工作台指南'}).waitFor();
      assert.equal(await start.count(),0);
      assert.deepEqual(issues,[]);
      return;
    }
    const initial = page.url();
    await enter.waitFor();
    await width(enter,'entry');
    const mark = loads.length;
    const mobile = screen==='mobile';
    if (mobile) {
      await button(page,'切换侧栏').click();
      await guide.click();
      await start.click();
    } else await enter.click();
    await modal.waitFor();
    await score(0,0);
    for (const [i,entry] of cases.entries()) {
      await blind(i);
      if (!i) await shot('blind',mobile?action('放行'):region('候选补丁'));
      // Exercise both paths for every case, including a completely incorrect run.
      const answer = verdict[entry.choices[Number(mobile)].decision];
      await action(answer).click();
      await reveal(entry,0,answer,!mobile);
      await action('对照补丁').click();
      await reveal(entry,1,answer,!mobile);
      await action('候选补丁').click();
      await patch(entry,0);
      await score(i+1,mobile?0:i+1);
      if (i+1<cases.length) await action('下一题').click();
    }
    await question(1).click();
    await result.waitFor();
    await score(5,mobile?0:5);
    await shot('finished',result);
    await action('重新挑战').click();
    await score(0,0);
    await blind(0);
    await question(5).click();
    await blind(4);
    // A keyboard vote after reset belongs to a new attempt. Closing also clears it.
    await action(verdict[cases[4].choices[0].decision]).press('Enter');
    await result.waitFor();
    await score(1,1);
    assert(compact(await result.innerText()).includes('你的选择：'+verdict[cases[4].choices[0].decision]));
    await shot('keyboard',result);
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
    await enter.click();
    await modal.waitFor();
    await score(0,0);
    await blind(0);
    await page.keyboard.press('Escape');
    await modal.waitFor({state:'detached'});
    assert.equal(page.url(),initial);
    const during = loads.slice(mark);
    assert.equal(during.length,1,'only the initial challenge module may be fetched');
    assert.match(during[0],/^\/assets\/DecisionLab-[A-Za-z0-9_-]{8}\.js$/);
    assert.deepEqual(issues,[]);
  } finally {
    await page.close();
  }
}

(async()=>{
  const [url,control,out] = process.argv.slice(2);
  for (const target of [url,control]) assert.match(target,/^http:\/\/127\.0\.0\.1:\d+$/);
  const {token,cases} = JSON.parse(fs.readFileSync(0,'utf8'));
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const desktop = {width:1280,height:820}, mobile = {width:390,height:844};
    await run(browser,control,out,cases,token,'team',desktop);
    console.log('Team mode: both challenge entries absent.');
    for (const [screen,viewport] of Object.entries({desktop,mobile})) {
      await run(browser,url,out,cases,null,screen,viewport);
      console.log(screen+': 5 votes + keyboard replay, 10 diffs, counts, repair, references, reset, one lazy script and no API requests.');
    }
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1;});
