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
    assert.match(
      await pg.locator('.demo-link').first().getAttribute('href'),
      /^([.][.]\/demo\/index[.]html|\/repomind\/)$/,
    )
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
    await pg.locator('.intro .light').click()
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
