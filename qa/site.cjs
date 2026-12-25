const { chromium } = require('playwright-core')
const path = require('path'),
  assert = require('node:assert/strict')
const base =
  process.argv[2] || require('url').pathToFileURL(path.resolve(__dirname, '../site/index.html')).href
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const problems = []
    const pg = await browser.newPage({
      viewport: { width: 1280, height: 800 },
      reducedMotion: 'no-preference',
    })
    pg.setDefaultTimeout(4500)
    pg.on('pageerror', (e) => problems.push(e.message))
    pg.on('console', (m) => {
      if (m.type() === 'error') problems.push(m.text().slice(0, 140))
    })
    await pg.goto(base)
    await pg.waitForTimeout(1100)
    async function checkLayout(name) {
      console.log(
        name,
        await pg.evaluate(() => [
          document.documentElement.scrollWidth,
          innerWidth,
          document.documentElement.scrollHeight,
        ]),
      )
      assert(await pg.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
    }
    await checkLayout('home')
    const version = require('../web/package.json').version
    const setup =
      'https://github.com/youngcarl/RepoMind/releases/download/v' +
      version +
      '/RepoMind-Setup-' +
      version +
      '-x64.exe'
    assert.deepEqual(await pg.locator('a.pill.dark').evaluateAll((links) => links.map((a) => a.href)), [
      setup,
      setup,
    ])
    assert.match(await pg.innerText('.version'), new RegExp(version.replaceAll('.', '[.]')))
    const actualHome = new URL(pg.url())
    const preview = actualHome.protocol === 'file:' || !actualHome.pathname.startsWith('/repomind/')
    const demo = new URL(preview ? '../demo/index.html' : '/repomind/demo/', actualHome).href
    const links = await pg.locator('.demo-link').evaluateAll((list) => list.map((a) => a.href))
    assert.deepEqual(links, Array(4).fill(demo))
    assert.equal(await pg.locator('.intro .demo-link').innerText(), '在线体验')
    const rendered = async () =>
      await pg.evaluate(() => {
        const data = document.querySelector('#glass').toDataURL()
        return data.length + data.slice(-240)
      })
    const a = await rendered()
    await pg.waitForTimeout(160)
    assert.notEqual(a, await rendered())
    await pg.locator('#motion').click()
    await pg.waitForTimeout(120)
    const b = await rendered()
    await pg.waitForTimeout(220)
    assert.equal(b, await rendered())
    await pg.locator('.tools a').nth(1).click()
    assert.equal(await pg.innerText('#providerTitle'), 'DeepSeek')
    await pg.locator('.choices button').last().click()
    assert.equal(await pg.innerText('#providerTitle'), 'OpenRouter')
    await pg.locator('.connect summary').click()
    assert(await pg.locator('.connect li').first().isVisible())
    await pg.fill('#query', '密钥')
    assert((await pg.locator('#answers details').count()) > 0)
    await pg.fill('#query', 'not_an_example')
    assert.equal(await pg.locator('#answers details').count(), 0)
    await pg.locator('#lang').click()
    assert((await pg.innerText('h1')).includes('Ship'))
    await pg.locator('#lang').click()
    await pg.locator('#motion').click()
    await pg.locator('.intro .demo-link').click()
    await pg.waitForURL(demo)
    assert.match(await pg.title(), /RepoMind · 补丁评审体验/)
    await pg.goBack()
    await pg.locator('h1').waitFor()
    await pg.locator('#nav a[href="#review"]').click()
    await pg.waitForTimeout(1000)
    await checkLayout('review')
    await pg.locator('.zoom').first().click()
    assert(await pg.locator('dialog').isVisible())
    await pg.keyboard.press('Escape')
    await pg.emulateMedia({ reducedMotion: 'reduce' })
    await pg.waitForTimeout(120)
    assert.equal(await pg.getAttribute('#motion', 'aria-pressed'), 'true')
    for (let width of [1707, 1024, 905, 768, 740, 390, 320]) {
      await pg.setViewportSize({ width, height: 844 })
      await pg.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
      await pg.waitForTimeout(130)
      if (width === 390) {
        await checkLayout('mobile')
        await pg.locator('#menu').click()
        await pg.locator('#nav a[href="#guide"]').click()
        assert(!(await pg.locator('#nav').isVisible()))
      }
      const delta = await pg.evaluate(() => document.documentElement.scrollWidth - innerWidth)
      assert(
        await pg.locator('#glass').evaluate((c) => {
          const box = c.getBoundingClientRect()
          return (
            Math.abs(box.x + box.width / 2 - innerWidth * (innerWidth <= 740 ? 0.5 : 0.74)) <
            innerWidth * 0.05
          )
        }),
        'off-center glass ' + width,
      )
      assert(delta <= 1, 'overflow ' + width + ' ' + delta)
    }
    // The motion switch controls all animations, not only the hero.
    const center = (sel) =>
      pg.locator(sel).evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }))
    await pg.setViewportSize({ width: 1280, height: 800 })
    await center('#step2')
    await pg.locator('.journey a[href="#step2"][aria-current="step"]').waitFor()
    assert.equal(await pg.locator('.cascade article[data-read]').getAttribute('id'), 'step2')
    assert.equal(
      await pg
        .locator('.cascade article')
        .last()
        .evaluate((el) => getComputedStyle(el).transform),
      'none',
    )
    await center('.connect')
    const activeStep = () => pg.locator('.rm-step[aria-current="step"]').innerText()
    const before = await activeStep()
    await pg.locator('.rm-demo button').click()
    assert.notEqual(before, await activeStep())
    await pg.locator('#motion').click()
    await pg.locator('.rm-demo button').click()
    await pg
      .locator('.rm-current .rm-step')
      .getByText('测试回复', { exact: true })
      .waitFor({ timeout: 4000 })
    await pg.locator('.choices [data-provider="0"]').click()
    assert.equal(await pg.locator('.rm-current .rm-step span').innerText(), '请求模型列表')
    await center('#guide')
    await pg.locator('#query').fill('')
    const help = pg.locator('#answers summary').first()
    await help.click()
    await pg.waitForTimeout(430)
    assert(
      await pg
        .locator('#answers details')
        .first()
        .evaluate((el) => el.open),
    )
    await help.click()
    await pg.waitForTimeout(430)
    assert(
      !(await pg
        .locator('#answers details')
        .first()
        .evaluate((el) => el.open)),
    )
    await center('#download')
    const pose = () => pg.locator('#plane').getAttribute('transform')
    const flying = await pose()
    await pg.waitForTimeout(280)
    assert.notEqual(flying, await pose())
    await pg.locator('#motion').click()
    await pg.waitForTimeout(160)
    const stopped = await pose()
    await pg.waitForTimeout(180)
    assert.equal(stopped, await pose())
    assert.equal(
      await pg.evaluate(() => document.getAnimations().filter((a) => a.playState === 'running').length),
      0,
    )
    console.log('motion: review, model cycle, help, flight and global pause OK')
    console.log('demo href', await pg.locator('.demo-link').first().getAttribute('href'))
    console.log('page problems', problems)
    assert.equal(problems.length, 0)
    console.log('ALL PASS')
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e.message)
  process.exitCode = 1
})
