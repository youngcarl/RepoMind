// Offline QA for the two fixed legacy cohorts and this run's paired outcomes.
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const { readFile } = require('node:fs/promises')
const { resolve } = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const root = resolve(process.argv[2])
  const scores = JSON.parse(await readFile(root + '.json', 'utf8'))
  assert.equal(scores.results.length, 100)
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    /^(PATH|HOME|USERPROFILE|WINDIR|SYSTEMROOT|TEMP|TMP|APPDATA|LOCALAPPDATA|SYSTEMDRIVE|LANG)$/i.test(key)))
  const browser = await chromium.launch({channel:process.env.QA_BROWSER || 'chrome', headless:true, env})
  try {
    const page = await browser.newPage({offline:true})
    const errors = []
    page.on('pageerror', e => errors.push(e.name))
    for (const width of [1280,390]) {
      await page.setViewportSize({width,height:860})
      await page.goto(pathToFileURL(root+'.html').href)
      const count = () => page.locator('article:visible').count()
      assert.equal(await count(), 100)
      for (const [status, size] of Object.entries(scores.paired.transitions)) {
        await page.locator('button[data-state="'+status+'"]').click()
        assert.equal(await count(), size)
      }
      for(const [cohort, n] of [['regressed',8],['remaining',27]]) {
        await page.locator('button[data-cohort="'+cohort+'"]').click()
        assert.equal(await count(), n)
        assert.equal(await page.locator('article:visible .observation').count(), n)
      }
      await page.locator('#reset').click()
      await page.locator('#find').fill(scores.results[0].id)
      assert.equal(await count(),1)
      await page.locator('#find').fill('NO_MATCH___000')
      assert.equal(await count(),0)
      assert(await page.locator('#empty').isVisible())
      await page.locator('#reset').click()
      assert.equal(await count(),100)
      await page.locator('article summary').first().click()
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      console.log('comparison',width, 'cohorts, transitions, search and reset OK')
    }
    assert.deepEqual(errors,[])
  } finally {
    await browser.close()
  }
}
main().catch(e=>{console.error(e.message);process.exitCode=1})
