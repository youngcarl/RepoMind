// Two isolated Chrome contexts talking to a real, disposable demo instance.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');

(async()=>{
  const [url,out] = process.argv.slice(2);
  const errors = [];
  const browser = await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true});
  const button = (view,name) => view.getByRole('button',{name,exact:true});
  const note = '门槛比较使用的是分。请确认低于、等于和高于门槛的边界值分别如何处理？';
  const reply = '测试已覆盖了三个金额：19,999 分不减，20,000 分减 2,000，40,000 分也只减一次。';
  const page = async(width)=>{
    const p = await browser.newPage({viewport:{width,height:820},acceptDownloads:true});
    p.setDefaultTimeout(6500);
    p.on('pageerror',e=>errors.push(e.message));
    p.on('response',r=>{
      if (!r.url().startsWith(url+'/') || r.status()>=400) errors.push([r.url(),r.status()]);
    });
    await p.goto(url);
    await button(p,'评审变更').waitFor();
    return p;
  };
  const shot = async(p,file)=>{
    const bytes = await p.screenshot({type:'jpeg',quality:86,path:path.join(out,file+'.jpg')});
    assert(bytes.length<500000);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth===innerWidth),'overflow '+file);
  };
  const center = async p=>{
    const card = p.getByRole('region',{name:'行讨论 shop/pricing.py 新行 7'});
    await card.evaluate(el=>el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'}));
    assert(await card.evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return rect.left>=0 && rect.right<=innerWidth && rect.top>=0 && rect.bottom<=innerHeight;
    }),'discussion should fit the page');
  };
  const changed = async(p,name,revision)=>{
    const result=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes('/threads'));
    await button(p,name).click();
    const response=await result;
    assert.equal(response.status(),200);
    assert.equal((await response.json()).revision,revision);
  };
  try {
    const author=await page(390);
    const review=await page(1280);
    await review.getByTitle('当前身份',{exact:true}).click();
    await button(review,'切换为评审人').click();
    await button(review,'发起讨论 shop/pricing.py 新行 7').click();
    await review.getByLabel('讨论内容',{exact:true}).fill(note);
    await changed(review,'发布讨论',1);
    await review.getByText(note,{exact:true}).waitFor();
    await button(review,'评审变更').click();
    const dialog=review.getByRole('dialog');
    await dialog.getByText(/有 1 条讨论待解决/).waitFor();
    assert(await button(dialog,'通过').isDisabled());
    assert(await button(dialog,'驳回').isEnabled());
    await shot(review,'threads-blocked');
    await review.keyboard.press('Escape');
    await dialog.waitFor({state:'hidden'});
    await button(author,'刷新讨论').click();
    await button(author,'评审讨论').click();
    await button(author,'定位讨论 shop/pricing.py 新行 7').click();
    await button(author,'回复讨论').click();
    await author.getByLabel('回复内容',{exact:true}).fill(reply);
    await changed(author,'提交回复',2);
    await author.getByText(reply,{exact:true}).first().waitFor();
    await center(author);
    await shot(author,'threads-mobile');
    assert.equal(await button(author,'解决讨论').count(),0);
    await button(review,'刷新讨论').click();
    await button(review,'解决讨论').waitFor();
    await center(review);
    await review.evaluate(()=>{
      const card=document.querySelector('.thread-card');
      for(let parent=card.parentElement;parent;parent=parent.parentElement){
        parent.scrollTop=0;
      }
      window.scrollTo({top:0,behavior:'instant'});
    });
    await shot(review,'threads');
    await changed(review,'解决讨论',3);
    await button(review,'评审变更').click();
    await dialog.getByText(/已核对 1 条讨论，无待解决项/).waitFor();
    await dialog.locator('textarea').fill('已核对阈值与单次优惠限制。');
    await button(dialog,'通过').click();
    await button(dialog,'确认通过').click();
    const download = review.waitForEvent('download');
    await button(review,'下载交付包').click();
    await (await download).saveAs(path.join(out,'reviewed.zip'));
    await author.reload();
    await button(author,'下载交付包').waitFor();
    await author.getByText(reply,{exact:true}).first().waitFor();
    assert.equal(await button(author,'回复讨论').count(),0);
    assert.deepEqual(errors,[]);
    console.log('Chrome review: new line 7 -> approval blocked -> mobile author reply -> reviewer resolution -> approval -> read-only history.');
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1});
