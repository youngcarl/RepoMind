// Offline QA: the first-only JSON, rendered metrics, per-task evidence and filters must agree.
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const { readFile } = require('node:fs/promises')
const { resolve } = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const root = resolve(process.argv[2])
  const scores = JSON.parse(await readFile(root + '.json', 'utf8'))
  assert.deepEqual(scores.versions, ['1.1.61', '1.1.62'])
  assert.equal(scores.new_first.profile, 'challenge-v8')
  assert.equal(scores.results.length, 100)
  const grades = {passed: '通过', independent: '问题未修复', upstream: '回归失败',
    unavailable: '无判定', scope: '范围不符'}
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
      const versions = ['v58_first', 'v59_first', 'v60_first', 'old_first', 'new_first']
      const table = await page.locator('#runs tbody tr').evaluateAll(rows =>
        rows.map(row => [...row.cells].slice(1).map(c => c.textContent.replaceAll(',', ''))))
      assert.deepEqual(table, versions.map(key => {
        const s = scores[key]
        const u = s.total_usage
        return [s.delivered, s.failed, s.unavailable, s.first_edit_deliveries, s.repairs,
          u.reported_calls + ' / ' + u.calls, u.input_tokens, u.output_tokens].map(String)
      }))
      for (const key of ['execution', 'challenge']) {
        const cells = await page.locator('#' + key + ' [data-metric]').evaluateAll(nodes =>
          nodes.map(el => [el.dataset.metric, Number(el.querySelector('b').textContent)]))
        assert.deepEqual(Object.fromEntries(cells), scores.new_first[key])
      }
      const evidence = await page.locator('article').evaluateAll(cards => cards.map(card => ({
        state: card.dataset.state,
        notes: [...card.querySelectorAll('.observation p')].map(el => el.textContent),
        rounds: card.querySelectorAll('.trial tbody tr').length,
        swaps: [...card.querySelectorAll('.trial tbody th')].filter(el => el.textContent.includes('执行换选')).length,
        grades: [...card.querySelectorAll('.trial tbody th')].map(el => el.textContent.split(' · 上游')[1]).filter(Boolean),
        probes: [...card.querySelectorAll('.trial pre')].map(el => el.textContent),
        challenge: [...card.querySelectorAll('.chips span')].slice(0, 6).map(el => Number(el.textContent.split(' ').at(-1))),
      })))
      assert.deepEqual(evidence, scores.results.map(row => ({
        state: row.transition,
        notes: row.diagnostic ? ['observation', 'hypothesis', 'action'].map(k => row.diagnostic[k]) : [],
        rounds: row.execution.rounds ? 1 + 2 * row.execution.rounds.length : 0,
        swaps: (row.execution.rounds || []).filter(r => r.static !== r.selected).length,
        grades: (row.grades || []).filter(Boolean).map(state => grades[state]),
        probes: (row.execution.probes || []).map(p => (p.source || '脚本已隐藏').replace(/\r\n?/g, '\n').replace(/^\n/, '')),
        challenge: ['mutants', 'killed', 'comparisons', 'drift', 'branch_swaps', 'repairs'].map(k => row.challenge_counts[k]),
      })))
      for (const [status, n] of Object.entries(scores.paired.transitions)) {
        await page.locator('button[data-state="' + status + '"]').click()
        assert.equal(await count(), n)
      }
      for (const [cohort, n] of [['regression', 5], ['unavailable', 1], ['other', 25]]) {
        await page.locator('button[data-cohort="' + cohort + '"]').click()
        assert.equal(await count(), n)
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
      console.log('comparison', width, 'usage, probes, mutations, diagnostics, filters and search OK')
    }
    assert.deepEqual(errors, [])
  } finally {
    await browser.close()
  }
}
main().catch(e => { console.error(e.message.slice(0, 3000)); process.exitCode = 1 })
