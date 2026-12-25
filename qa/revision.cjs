const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');

(async () => {
  const [url,out] = process.argv.slice(2);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+$/);
  const input = readline.createInterface({input:process.stdin});
  const messages = input[Symbol.asyncIterator]();
  const fixture = JSON.parse((await messages.next()).value);
  const {tokens,parent,query,prior,previous,revised,revision,comment,discussion} = fixture;
  const desktop = {width:1280,height:820}, mobile = {width:390,height:844};
  const issues = [], posts = [];
  const button = (page,name)=>page.getByRole('button',{name,exact:true});
  const region = (page,name)=>page.getByRole('region',{name,exact:true});
  const modal = (page,name)=>page.getByRole('dialog',{name,exact:true});
  const task = id=>'/api/tasks/'+id;
  const inTask = (page,id)=>page.waitForURL(u=>new URLSearchParams(u.hash.slice(1)).get('task')===id);
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  const login = async (who,id,viewport)=>{
    const page = await browser.newPage({viewport,serviceWorkers:'block'});
    page.setDefaultTimeout(9500);
    await page.route('**/*',route=>{
      const req = route.request();
      const address = new URL(req.url());
      if (address.origin===url) {
        if (req.method()==='GET') return route.continue();
        if (req.method()==='POST' && (address.pathname==='/api/context/preview' ||
            /^\/api\/tasks\/[a-f0-9]+\/(review|revise)$/.test(address.pathname))) {
          posts.push(address.pathname);
          return route.continue();
        }
      }
      issues.push(['blocked',req.method(),address.pathname]);
      return route.abort('blockedbyclient');
    });
    page.on('pageerror',err=>issues.push(err.message));
    page.on('response',r=>{
      if (r.status()===401 && r.url()===url+'/api/session') return;
      if (r.status()>=400) issues.push([new URL(r.url()).pathname,r.status()]);
    });
    await page.goto(url+'/#'+new URLSearchParams({repo:query.repo_id,page:'task',task:id}));
    await page.getByLabel('访问密钥').fill(tokens[who]);
    await button(page,'登录').click();
    return page;
  };
  const shot = async (page,name,focus)=>{
    await page.evaluate(()=>document.fonts.ready);
    await focus.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
    for (const el of [page.getByRole('dialog'),focus]) {
      assert(await el.evaluate(element=>{
        const box = element.getBoundingClientRect();
        return box.left>=-1 && box.right<=innerWidth+1 && box.top<innerHeight &&
          box.bottom>0 && element.scrollWidth<=element.clientWidth+1;
      }),'clipped dialog: '+name);
    }
    const bytes = await page.screenshot({type:'jpeg',quality:80,scale:'css',animations:'disabled'});
    assert(bytes.length<500000);
    fs.writeFileSync(path.join(out,'revision-'+name+'.jpg'),bytes);
  };
  const action = async (page,trigger,endpoint,status=200,method='POST')=>{
    const pending = page.waitForResponse(r=>r.url()===url+endpoint && r.request().method()===method);
    await trigger.click();
    const response = await pending;
    assert.equal(response.status(),status,endpoint);
    return response;
  };
  const clean = data=>{
    for (const value of [comment,discussion,'R-417','T-263']) assert(!JSON.stringify(data).includes(value));
  };
  try {
    // A reviewer rejects the first proposal with an unresolved, private line discussion.
    const first = await login('reviewer',parent,desktop);
    await button(first,'评审变更').click();
    const review = modal(first,'评审变更');
    await review.getByText(/有 1 条讨论待解决/).waitFor();
    assert(await button(review,'通过').isDisabled());
    await button(review,'驳回').click();
    await review.getByLabel('评审意见').fill(comment);
    await shot(first,'reject-desktop',review);
    const rejection = await action(first,button(review,'确认驳回'),task(parent)+'/review');
    const rejected = await rejection.json();
    assert.equal(rejected.status,'rejected');
    assert.match(rejected.rejection_digest,/^[a-f0-9]{64}$/);
    await review.waitFor({state:'hidden'});
    assert.equal(await button(first,'发起返修').count(),0);
    await first.close();

    const peer = await login('peer',parent,mobile);
    await peer.getByText(comment,{exact:true}).waitFor();
    assert.equal(await button(peer,'发起返修').count(),0);
    await peer.close();

    const owner = await login('author',parent,desktop);
    const btn = name=>button(owner,name);
    await btn('发起返修').click();
    const compose = modal(owner,'发起返修');
    const note = region(compose,'驳回意见');
    await note.getByText(comment,{exact:true}).waitFor();
    assert.equal(await note.getByRole('textbox').count(),0);
    const field = compose.getByRole('textbox',{name:/任务描述/});
    assert.equal(await field.inputValue(),query.prompt);
    const preview = btn('预览外发内容');
    const consent = compose.getByRole('checkbox',{name:'同意远程外发'});
    const submit = btn('提交返修');
    assert(await preview.isDisabled());
    await field.fill('  '+query.prompt.replace('结算','结  算')+'  ');
    assert(await preview.isDisabled());
    await shot(owner,'draft-desktop',note);
    await btn('调整外发范围').click();
    assert.equal(await btn('固定文件 '+query.pinned_paths[0]).getAttribute('aria-pressed'),'true');
    assert(await compose.getByRole('checkbox',{name:'排除文件 '+query.excluded_paths[0]}).isChecked());
    await btn('调整外发范围').click();
    const preflight = async prompt=>{
      await field.fill(prompt);
      await region(compose,'外发预览').waitFor({state:'hidden'});
      assert(await submit.isDisabled());
      const response = await action(owner,preview,'/api/context/preview');
      const body = response.request().postDataJSON();
      clean(body);
      assert.deepEqual(body,{...query,prompt});
      const data = await response.json();
      assert.equal(data.revision,revision);
      assert.deepEqual(data.excluded_paths,query.excluded_paths);
      assert.deepEqual(data.pinned_paths,query.pinned_paths);
      await consent.waitFor();
      assert(!await consent.isChecked() && await submit.isDisabled());
      return data.digest;
    };
    const draft = await preflight('检查订单的退款分支和满减规则。');
    await consent.check();
    assert(await submit.isEnabled());
    await owner.setViewportSize(mobile);
    const current = await preflight(revised);
    assert.equal(new Set([previous,draft,current]).size,3);
    await shot(owner,'scope-mobile',region(compose,'固定关注文件'));
    await consent.check();
    const queued = await action(owner,submit,task(parent)+'/revise',202);
    const request = queued.request().postDataJSON();
    clean(request);
    assert.deepEqual(request,{...query,prompt:revised,mode:'remote',confirm_remote:true,
      context_digest:current,rejection_digest:rejected.rejection_digest});
    assert.match(queued.request().headers()['idempotency-key'],/^[a-zA-Z0-9._-]{8,96}$/);
    const child = await queued.json();
    assert.notEqual(child.id,parent);
    assert.equal(child.revision_of,parent);
    assert.equal(child.status,'queued');
    assert.equal(child.repo_id,query.repo_id);
    assert.equal(child.context_digest,current);
    assert.equal(child.usage.calls,0);
    await inTask(owner,child.id);
    process.stdout.write('queued\n');
    assert.equal((await messages.next()).value,'processed');

    const read = async suffix=>{
      const response = await owner.request.get(url+suffix,{
        headers:{Authorization:'Bearer '+tokens.author},maxRedirects:0,
      });
      assert.equal(response.status(),200);
      return response.json();
    };
    const completed = await read(task(child.id));
    assert.equal(completed.status,'pending_review');
    assert.equal(completed.requested_by,rejected.requested_by);
    assert.equal((await read(task(parent))).revision_id,child.id);
    assert.deepEqual((await read(task(child.id)+'/threads')).threads,[]);
    const currentHash = createHash('sha256').update(completed.diff).digest('hex');
    const compare = btn('对比返修');
    const response = await action(owner,compare,task(child.id)+'/revision/diff',200,'GET');
    const delta = await response.json();
    clean(delta);
    assert.deepEqual([delta.parent_id,delta.child_id,delta.revision],[parent,child.id,revision]);
    assert.deepEqual([delta.prior_sha256,delta.current_sha256],[prior,currentHash]);
    assert.equal(delta.omitted,false);
    assert.deepEqual(Object.fromEntries(delta.paths.map(p=>[p.path,p.status])),{
      'shop/checkout.py':'dropped','shop/pricing.py':'modified',
      'shop/refunds.py':'added','tests/test_checkout.py':'retained',
    });
    assert(!delta.diff.includes('tests/test_checkout.py'));
    const diffDialog = modal(owner,'对比返修');
    const files = region(diffDialog,'文件变化');
    const code = region(diffDialog,'提案差异');
    await files.waitFor();
    const labels = {retained:'保留',added:'新增',dropped:'移除',modified:'修改'};
    for (const {path,status} of delta.paths) {
      const row = files.locator('.rev-paths > div').filter({hasText:path});
      assert.equal((await row.locator('b').innerText()).trim(),labels[status]);
    }
    await code.locator('.row.add code').filter({hasText:'status == OrderStatus.REFUNDED'}).waitFor();
    await code.locator('.row.remove code').filter({hasText:'checkout is not payable'}).waitFor();
    const digests = diffDialog.getByText('完整版本与摘要',{exact:true});
    await digests.click();
    for (const hash of [prior,currentHash,revision]) {
      await diffDialog.getByText(hash,{exact:true}).waitFor();
    }
    await shot(owner,'bindings-mobile',diffDialog.locator('details.scope-digest'));
    await digests.click();
    await shot(owner,'changes-mobile',files);
    await owner.setViewportSize(desktop);
    await shot(owner,'changes-desktop',files);
    await shot(owner,'diff-desktop',code);
    await owner.keyboard.press('Escape');
    await diffDialog.waitFor({state:'hidden'});
    await btn('查看被驳回任务').click();
    await inTask(owner,parent);
    await btn('查看返修任务').waitFor();
    assert.equal(await btn('发起返修').count(),0);
    await btn('查看返修任务').click();
    await inTask(owner,child.id);
    await compare.waitFor();

    // A clean reviewer session must approve the new proposal and its own thread state.
    const second = await login('reviewer',child.id,mobile);
    await button(second,'评审变更').click();
    const approval = modal(second,'评审变更');
    await approval.getByText(/已核对 0 条讨论/).waitFor();
    await approval.getByLabel('评审意见').fill('核对退款分支及保留用例，返修通过。');
    await shot(second,'approval-mobile',approval);
    const approved = await action(second,button(approval,'确认通过'),task(child.id)+'/review');
    assert.equal(approved.request().postDataJSON().patch_sha256,currentHash);
    assert.equal((await approved.json()).status,'approved');
    await button(second,'下载补丁').first().waitFor();
    assert.deepEqual(await read(task(child.id)+'/revision/diff'),delta);
    assert.deepEqual(posts,[task(parent)+'/review','/api/context/preview','/api/context/preview',
      task(parent)+'/revise',task(child.id)+'/review']);
    assert.deepEqual(issues,[]);
  } finally {
    input.close();
    await browser.close();
  }
})().catch(err=>{console.error(err);process.exitCode=1});
