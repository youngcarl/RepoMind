// Offline QA: compare the rendered first-run data and filters with the paired JSON.
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const { readFile } = require('node:fs/promises')
const { resolve } = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const root = resolve(process.argv[2])
  const scores = JSON.parse(await readFile(root + '.json', 'utf8'))
  assert.deepEqual(scores.versions, ['1.1.60', '1.1.61'])
  assert.equal(scores.results.length, 100)
  const allowed = ['PATH', 'HOME', 'USERPROFILE', 'WINDIR', 'SYSTEMROOT', 'TEMP', 'TMP',
    'APPDATA', 'LOCALAPPDATA', 'SYSTEMDRIVE', 'LANG']
  const env = Object.fromEntries(allowed.filter(k => process.env[k]).map(k => [k, process.env[k]]))
  const browser = await chromium.launch({channel: process.env.QA_BROWSER || 'chrome', headless: true, env})
  try {
    const page = await browser.newPage({offline: true})
    const errors = []
    page.on('pageerror', e => errors.push(e.name))
    page.on('request', req => { if (!req.url().startsWith('file:')) errors.push('external request') })
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 860})
      await page.goto(pathToFileURL(root + '.html').href)
      const count = () => page.locator('article:visible').count()
      assert.equal(await count(), 100)
      assert.equal(await page.locator('#runs tbody tr').count(), 4)
      assert.equal(await page.locator('article .trial').count(),scores.new_first.execution.tasks)
      assert.equal(await page.locator('article .trial tbody tr').count(),scores.new_first.execution.tasks+2*scores.new_first.execution.rounds)
      const metrics = ['tasks', 'tests', 'red', 'green', 'rounds', 'parallel', 'selected_alt', 'result_swaps']
      assert.deepEqual((await page.locator('#execution b').allTextContents()).map(Number),
        metrics.map(k => scores.new_first.execution[k]))
      for (const [status, n] of Object.entries(scores.paired.transitions)) {
        await page.locator('button[data-state="' + status + '"]').click()
        assert.equal(await count(), n)
      }
      for (const [cohort, n] of [['regression', 4], ['unavailable', 4], ['other', 28]]) {
        await page.locator('button[data-cohort="' + cohort + '"]').click()
        assert.equal(await count(), n)
        assert.equal(await page.locator('article:visible .observation').count(), n)
        const first = page.locator('article:visible').first()
        await first.locator('summary').click()
        assert(await first.locator('.observation').isVisible())
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      }
      const sample = scores.results.find(row => row.diagnostic?.group === 'other')
      const category = sample.diagnostic.category
      await page.locator('#category').selectOption(category)
      await page.locator('#project').selectOption(sample.project)
      assert.equal(await count(), scores.results.filter(row => row.project === sample.project &&
        row.diagnostic?.group === 'other' && row.diagnostic.category === category).length)
      await page.locator('#reset').click()
      const longestId = scores.results.map(row => row.id).sort((a, b) => b.length - a.length)[0]
      await page.locator('#find').fill(longestId)
      assert.equal(await count(), 1)
      await page.locator('#find').fill('NO_MATCH___000')
      assert.equal(await count(), 0)
      assert(await page.locator('#empty').isVisible())
      await page.locator('#reset').click()
      assert.equal(await count(), 100)
      console.log('comparison', width, 'metrics, cohorts, transitions, filters, search and reset OK')
    }
    assert.deepEqual(errors, [])
  } finally {
    await browser.close()
  }
}
main().catch(e => { console.error(e.message); process.exitCode = 1 })
