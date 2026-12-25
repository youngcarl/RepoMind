// Keyboard-only launch and dismissal on one real demo tab. Route through
// loopback GETs only; a visible offscreen drawer entry is not a focus target.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');

async function verify(page,origin) {
  const issues = [];
  await page.context().route('**/*',route=>{
    const request = route.request(), url = new URL(request.url());
    if (url.origin===origin && request.method()==='GET') return route.continue();
    issues.push([request.method(),url.pathname]);
    return route.abort('blockedbyclient');
  });
  page.on('pageerror',e=>issues.push(e.message));
  page.on('response',r=>{if (r.status()>=400) issues.push([r.status(),r.url()]);});
  const button = name=>page.getByRole('button',{name,exact:true});
  const dialog = name=>page.getByRole('dialog',{name,exact:true});
  const key = value=>page.keyboard.press(value);
  const paint = ()=>page.evaluate(()=>new Promise(resolve=>{
    requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()));
  }));
  const resize = async width=>{
    if (page.viewportSize().width===width) return;
    await page.setViewportSize({width,height:800});
    await paint();
  };
  const toggle = button('切换侧栏');
  let total = 0;
  const dismiss = async (title,expected,label)=>{
    const modal = dialog(title);
    await modal.waitFor();
    if (title==='评审挑战') await modal.getByRole('navigation',{name:'选择题目'}).waitFor();
    await paint();
    assert(await modal.evaluate(el=>el.contains(document.activeElement)),label+' lost dialog focus');
    await key('Escape');
    await modal.waitFor({state:'detached'});
    await paint();
    // Read focus directly before any Playwright action could restore it.
    const focus = await expected.evaluate(el=>{
      const active = document.activeElement;
      const box = el.getBoundingClientRect();
      const top = document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
      return {
        matches:active===el,
        visible:box.width>0 && box.height>0 && box.left>=0 && box.right<=innerWidth &&
          box.top>=0 && box.bottom<=innerHeight && el.contains(top),
        usable:!el.disabled && !el.closest('[inert]'),
        actual:active.getAttribute('aria-label')||active.tagName,
      };
    });
    assert(focus.matches && focus.visible && focus.usable,label+' '+JSON.stringify(focus));
    assert.equal(await page.getByRole('dialog').count(),0,label);
    total++;
  };

  await page.goto(origin);
  await button('评审变更').waitFor();
  const initial = page.url();
  for (const width of [1280,390]) {
    await resize(width);
    await toggle.focus();
    await key('Control+k');
    const query = dialog('搜索代码').getByRole('searchbox',{name:'搜索代码'});
    await query.waitFor();
    await paint();
    assert(await query.evaluate(el=>el===document.activeElement),'search focus at '+width);
    await dismiss('搜索代码',toggle,'Ctrl+K '+width);
    const challenge = button('评审挑战');
    if (await challenge.isVisible()) {
      await challenge.press('Enter');
      await dismiss('评审挑战',challenge,'top action '+width);
    }
  }
  // A drawer hands focus to its toggle before launching a dialog. If a
  // desktop trigger disappears while resizing, fall back to the same toggle.
  for (const [from,to] of [[1280,1280],[390,390],[1280,390],[390,1280],[901,900],[900,901]]) {
    const cases = from===to
      ? [['使用指南','工作台指南'],['新建任务','新建任务'],['切换仓库','切换仓库'],['使用指南','评审挑战']]
      : from<=901 && to<=901
        ? [['切换仓库','切换仓库'],['使用指南','评审挑战']]
        : [['新建任务','新建任务'],['使用指南','工作台指南']];
    for (const [name,title] of cases) {
      await resize(from);
      if (from<=900) {
        await toggle.press('Enter');
        await button('关闭菜单').waitFor();
      }
      const entry = button(name);
      await entry.press('Enter');
      if (title==='评审挑战') await button('开始评审挑战').press('Enter');
      await dialog(title).waitFor();
      await resize(to);
      await dismiss(title,from<=900 || to<=900?toggle:entry,from+'->'+to+' '+title);
    }
    console.log(from+' -> '+to+': '+cases.length+' sidebar returns passed');
  }
  assert.equal(page.url(),initial);
  assert.deepEqual(issues,[]);
  console.log(total+' keyboard launches returned focus to the expected visible controls.');
}

(async()=>{
  const origin = process.argv[2];
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const browser = await chromium.launch({
    channel:process.env.QA_BROWSER||'chrome',headless:true,
    args:['--disable-background-networking','--disable-component-update','--disable-sync',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    const page = await browser.newPage({viewport:{width:1280,height:800},serviceWorkers:'block'});
    page.setDefaultTimeout(6500);
    await verify(page,origin);
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
