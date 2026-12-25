// Offline interaction QA for an audited Sol100 HTML + scores JSON pair.
const { chromium } = require('playwright-core')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const { pathToFileURL } = require('node:url')
const { resolve } = require('node:path')

async function main() {
  const root = resolve(process.argv[2])
  const scores = JSON.parse(await fs.readFile(root + '.json', 'utf8'))
  assert.equal(scores[0].planned, 100)
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    /^(PATH|HOME|USERPROFILE|WINDIR|SYSTEMROOT|TEMP|TMP|APPDATA|LOCALAPPDATA|SYSTEMDRIVE|LANG)$/i.test(key)))
  const browser = await chromium.launch({channel:process.env.QA_BROWSER || 'chrome',headless:true,env})
  try {
    const page = await browser.newPage({offline:true})
    const errors = []
    page.on('pageerror', e => errors.push(e.name))
    for (const width of [1280,390]) {
      await page.setViewportSize({width, height:850})
      await page.goto(pathToFileURL(root + '.html').href)
      await page.reload()
      assert.equal(await page.locator('section').count(), scores.length)
      for (const batch of scores) {
        const section = page.locator('#' + batch.label)
        assert.equal(await section.locator('article').count(), batch.planned)
        assert.equal(await section.locator('.score strong').textContent(),(100 * batch.delivery_rate).toFixed(1) + '%')
        await section.locator('select').selectOption('delivered')
        assert.equal(await section.locator('article:visible').count(),batch.delivered)
        await section.locator('select').selectOption('')
        const field = section.locator('input')
        await field.fill(batch.results[0].id)
        assert.equal(await section.locator('article:visible').count(),1)
        await section.locator('article:visible summary').click()
        assert.equal(await section.locator('article:visible pre').textContent(),batch.results[0].question.trim().replace(/\r\n?/g,'\n'))
        await field.fill('')
        assert.equal(await section.locator('article:visible').count(),batch.planned)
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
      }
      console.log('offline report',width,scores.map(b=>b.planned),'filters, details, layout OK')
    }
    assert.deepEqual(errors,[])
  } finally {
    await browser.close()
  }
}
main().catch(e=>{console.error(e.name,e.message.slice(0,160));process.exitCode=1})
