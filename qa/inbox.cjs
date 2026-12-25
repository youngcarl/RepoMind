// Two browser identities exchange one real, older-than-history line discussion.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

(async () => {
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const data = JSON.parse(fs.readFileSync(0,'utf8'));
  const {tokens,repo,oldest,thread,remote,peer,waiting,reviews,note,answer} = data;
  const discussion = '/api/tasks/'+oldest+'/threads/'+thread;
  const desktop = {width:1280,height:820}, mobile = {width:390,height:844};
  const button = (page,name)=>page.getByRole('button',{name,exact:true});
  const heading = page=>page.getByRole('heading',{name:'评审收件箱',level:1,exact:true});
  const list = page=>page.getByRole('region',{name:'待办任务',exact:true});
  const issues = [], writes = [], requests = [], lookups = [];
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  const login = async (who,viewport)=>{
    const page = await browser.newPage({viewport,serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    await page.route('**/*',route=>{
      const request = route.request();
      const address = new URL(request.url());
      if (address.origin===url) {
        if (request.method()==='GET') {
          if (address.pathname==='/api/inbox') requests.push({who,query:address.searchParams});
          if (address.pathname==='/api/tasks') lookups.push(who+':/api/tasks');
          if (/^\/api\/(tasks|repos)\/[a-f0-9]+$/.test(address.pathname)) lookups.push(who+':'+address.pathname);
          return route.continue();
        }
        const step = who==='author'?'reply':'resolve';
        if (request.method()==='POST' && address.pathname===discussion+'/'+step) {
          writes.push([who,step]);
          return route.continue();
        }
      }
      issues.push([who,'blocked',request.method(),address.pathname]);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',r=>{
      if (r.status()===401 && r.url()===url+'/api/session') return;
      if (r.status()>=400) issues.push([who,new URL(r.url()).pathname,r.status()]);
    });
    const start = who==='reviewer'?data.newest:repo;
    const direct = who!=='peer';
    await page.goto(url+'/#'+new URLSearchParams({repo:start,page:direct?'inbox':'tasks'}));
    await page.getByLabel('访问密钥').fill(tokens[who]);
    await button(page,'登录').click();
    if (!direct) {
      if (viewport.width<900) await button(page,'切换侧栏').click();
      await button(page,'评审收件箱').click();
    }
    await heading(page).waitFor();
    return page;
  };
  const rows = async (page,ids)=>{
    await list(page).waitFor();
    await page.waitForFunction(expected=>{
      const controls = document.querySelectorAll('button[aria-label^="打开任务 "]');
      const ids = Array.from(controls,b=>b.getAttribute('aria-label').split(' ')[1]);
      return JSON.stringify(ids)===JSON.stringify(expected);
    },ids);
    const buttons = list(page).getByRole('button',{name:/^打开任务 /});
    assert.equal(await buttons.count(),ids.length);
    const content = await list(page).innerText();
    assert(!content.includes(note) && !content.includes(answer));
  };
  const filter = async (page,name,ids)=>{
    const choice = button(page,name);
    await choice.click();
    await rows(page,ids);
    assert.equal(await choice.getAttribute('aria-pressed'),'true',name);
  };
  const shot = async (page,name,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    if (!focus) {
      focus = heading(page);
      await focus.evaluate(el=>el.scrollIntoView({block:'start',behavior:'instant'}));
    }
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
    assert(await focus.evaluate(el=>{
      const r = el.getBoundingClientRect();
      return r.left>=-1 && r.right<=innerWidth+1 && r.top<innerHeight && r.bottom>0;
    }),'offscreen: '+name);
    const bytes = await page.screenshot({type:'jpeg',quality:82,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'inbox-'+name+'.jpg'),bytes);
  };
  const refresh = async page=>{
    const done = page.waitForResponse(r=>r.url().startsWith(url+'/api/inbox?'));
    await button(page,'刷新收件箱').click();
    const response = await done;
    assert.equal(response.status(),200);
    return response.json();
  };
  const locate = async page=>{
    await button(list(page),'打开任务 '+oldest).click();
    await page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('thread')===thread);
    const hash = new URLSearchParams(new URL(page.url()).hash.slice(1));
    assert.equal(hash.get('repo'),repo);
    assert.equal(hash.get('task'),oldest);
    const card = page.locator('#thread-'+thread);
    await card.getByText(note,{exact:true}).waitFor();
    // Check automatic focus before any Playwright action could scroll into view.
    await page.waitForFunction(id=>document.activeElement?.id==='thread-'+id,thread);
    return card;
  };
  const mutate = async (page,card,action,label)=>{
    const response = page.waitForResponse(r=>r.request().method()==='POST' &&
      r.url()===url+discussion+'/'+action);
    await button(card,label).click();
    const result = await response;
    assert.equal(result.status(),200);
    return result.json();
  };
  try {
    const other = await login('peer',{width:360,height:800});
    await rows(other,[peer]);
    assert.equal(await button(other,'待评审').count(),0);
    const row = button(other,'打开任务 '+peer);
    assert(await row.evaluate(el=>{
      const [actor,time,action] = ['.in-actor','time','.in-action']
        .map(selector=>el.querySelector(selector).getBoundingClientRect());
      const separate = (a,b)=>a.right<=b.left || a.bottom<=b.top || b.bottom<=a.top;
      return separate(actor,time) && separate(time,action) && separate(actor,action);
    }),'actor, timestamp and action overlap on narrow screen');
    await shot(other,'narrow-mobile');
    await other.close();

    const reviewer = await login('reviewer',desktop);
    await rows(reviewer,[waiting,...reviews.slice(0,9)]);
    assert.equal(await button(reviewer,'待回复').count(),0);
    await filter(reviewer,'待评审',reviews.slice(0,10));
    assert(await button(reviewer,'上一页').isDisabled());
    assert(await button(reviewer,'下一页').isEnabled());
    await shot(reviewer,'review-desktop');
    await button(reviewer,'下一页').click();
    await rows(reviewer,reviews.slice(10));
    assert(requests.some(r=>r.who==='reviewer' && r.query.get('kind')==='review' && r.query.has('cursor')));
    assert(await button(reviewer,'下一页').isDisabled());
    assert(await button(reviewer,'上一页').isEnabled());
    await shot(reviewer,'page-two-desktop');
    await button(reviewer,'上一页').click();
    await rows(reviewer,reviews.slice(0,10));
    await filter(reviewer,'待解决',[waiting]);

    const author = await login('author',mobile);
    await rows(author,[oldest,remote]);
    assert.equal(await button(author,'待解决').count(),0);
    await shot(author,'author-mobile');
    await filter(author,'当前快照',[oldest]);
    assert(requests.some(r=>r.who==='author' && r.query.get('repo_id')===repo));
    await filter(author,'全部快照',[oldest,remote]);
    await filter(author,'待返修',[remote]);
    for (const role of ['author','reviewer']) {
      assert(!lookups.some(p=>p.startsWith(role+':/api/tasks')),'Cold inbox loaded task payloads');
    }
    await button(list(author),'打开任务 '+remote).click();
    await button(author,'发起返修').waitFor();
    await author.goBack();
    await heading(author).waitFor();
    await rows(author,[remote]);
    await filter(author,'待回复',[oldest]);
    const reply = await locate(author);
    await shot(author,'thread-mobile',reply);
    await button(reply,'回复讨论').click();
    await reply.getByLabel('回复内容').fill(answer);
    const replied = await mutate(author,reply,'reply','提交回复');
    assert.equal(replied.revision,2);
    assert.equal(replied.threads[0].messages[1].body,answer);
    await reply.getByText(answer,{exact:true}).waitFor();

    const ready = await refresh(reviewer);
    assert.equal(ready.counts.resolve,2);
    await rows(reviewer,[oldest,waiting]);
    await shot(reviewer,'resolve-desktop');
    assert(!lookups.includes('reviewer:/api/tasks'),'Refresh must not fetch the task list');
    const resolution = await locate(reviewer);
    await resolution.getByText(answer,{exact:true}).waitFor();
    await shot(reviewer,'thread-desktop',resolution);
    const resolved = await mutate(reviewer,resolution,'resolve','解决讨论');
    assert.equal(resolved.revision,3);
    assert.equal(resolved.threads[0].resolved_by,'Morgan');
    await resolution.getByText('已解决',{exact:true}).waitFor();
    await reviewer.goBack();
    await heading(reviewer).waitFor();
    const final = await refresh(reviewer);
    assert.equal(final.counts.review,13);
    assert.equal(final.counts.resolve,1);
    await rows(reviewer,[waiting]);
    await filter(reviewer,'待评审',[oldest,...reviews.slice(0,9)]);
    await shot(reviewer,'returned-desktop');
    await author.goBack();
    await heading(author).waitFor();
    const cleared = await refresh(author);
    assert.equal(cleared.counts.reply,0);
    await list(author).getByText('暂无待回复任务',{exact:true}).waitFor();
    await filter(author,'全部待办',[remote]);
    await shot(author,'remaining-mobile');
    assert.deepEqual(writes,[['author','reply'],['reviewer','resolve']]);
    // The task and its repo were outside both 100-row lists. A warm cached
    // selection cannot substitute for a cold retrieval by each identity.
    for (const who of ['author','reviewer']) {
      assert(lookups.includes(who+':/api/tasks/'+oldest));
      assert(lookups.includes(who+':/api/repos/'+repo));
    }
    assert(lookups.includes('author:/api/tasks/'+remote));
    assert(lookups.includes('author:/api/repos/'+data.remote_repo));
    assert.deepEqual(issues,[]);
  } finally {
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
