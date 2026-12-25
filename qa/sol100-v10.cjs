// No network: cross-check the rendered .63 and .64 false greens, delivery and evidence.
const assert = require('node:assert/strict')
const { chromium } = require('playwright-core')
const { readFile } = require('node:fs/promises')
const { resolve } = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const prefix = resolve(process.argv[2])
  const scores = JSON.parse(await readFile(prefix + '.json', 'utf8'))
  const rows = scores.results
  assert.deepEqual(scores.versions, ['1.1.63', '1.1.64'])
  assert.equal(scores.new_first.profile, 'judge-v10')
  assert.equal(rows.length, 100)
  const allowed = ['PATH', 'HOME', 'USERPROFILE', 'WINDIR', 'SYSTEMROOT', 'TEMP', 'TMP',
    'APPDATA', 'LOCALAPPDATA', 'SYSTEMDRIVE', 'LANG']
  const env = Object.fromEntries(allowed.filter(k => process.env[k]).map(k => [k, process.env[k]]))
  const browser = await chromium.launch({channel: process.env.QA_BROWSER || 'chrome', headless: true, env})
  try {
    const page = await browser.newPage({offline:true})
    const errors = []
    page.on('pageerror', e => errors.push(e.name))
    page.on('request', r => { if (!r.url().startsWith('file:')) errors.push('external request') })
    const count = () => page.locator('article:visible').count()
    const verifyWidth = async () => {
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    }
    for (const width of [1280,390]) {
      await page.setViewportSize({width,height:840})
      await page.goto(pathToFileURL(prefix + '.html').href)
      assert.equal(await count(), 100)
      await verifyWidth()
      const versions = ['v58_first','v59_first','v60_first','v61_first','v62_first','old_first','new_first']
      const table = await page.locator('#runs tbody tr').evaluateAll(list =>
        list.map(r => [...r.cells].slice(1).map(c => c.textContent.replaceAll(',', ''))))
      assert.deepEqual(table,versions.map(k => {
        const b = scores[k]
        const u = b.total_usage
        return [b.delivered, b.first_edit_deliveries,b.failed,b.unavailable,b.repairs,
          u.reported_calls + ' / ' + u.calls,u.input_tokens,u.output_tokens].map(String)
      }))
      for (const [id, section] of [['execution','execution'],['challenge','challenge'],['contracts','contract'],['judge','judge']]) {
        const metrics = await page.locator('#'+id+' [data-metric]').evaluateAll(list =>
          list.map(el => [el.dataset.metric, Number(el.querySelector('b').textContent)]))
        assert.deepEqual(Object.fromEntries(metrics), scores.new_first[section])
      }
      const indicators = await page.locator('#signals tbody tr').evaluateAll(list =>
        list.map(r => [...r.cells].map(c => c.textContent.trim())))
      assert.equal(indicators.length,7)
      for (const [idx,key] of ['old_signals','new_signals'].entries()) {
        const m = scores[key]
        const cells = indicators[idx]
        assert.deepEqual(cells.slice(1,5).map(Number), [m.graded,m.green,m.independent,m.upstream])
        assert.equal(cells[5].split(' · ')[0],m.green ? m.green_failed+'/'+m.green : '无可比轮次')
        assert.deepEqual([Number(cells[6]),parseInt(cells[7]),Number(cells[8])], [m.not_green_passed,m.affected,m.repeated])
      }
      const groups = [scores.old_extra_signals.five_green, scores.extra_signals.five_green,
        scores.judge_signals.seven_green, scores.judge_signals.extra_red, scores.judge_signals.extra_unknown]
      for (const [idx,x] of groups.entries()) {
        assert.deepEqual(indicators[idx+2].slice(1,5).map(Number), [x.graded,x.passed,x.independent,x.upstream])
      }
      const trust = await page.locator('#slots tbody tr').evaluateAll(list =>
        list.map(r => [...r.cells].slice(1).map(c => c.textContent.trim().split(' · ')[0])))
      const ratio = (n,d) => d ? n+'/'+d : '无可比轮次'
      assert.equal(trust.length,7)
      assert.deepEqual(trust,scores.trust.slots.map(s => [ratio(s.trusted,s.probes),
        ratio(s.green_failed,s.green),ratio(s.red_passed,s.red),String(s.unknown)]))
      const bands = await page.locator('#bands tbody tr').evaluateAll(list =>
        list.map(r => [...r.cells].slice(1).map(c => c.textContent.trim().split(' · ')[0])))
      assert.deepEqual(bands,['trusted','weak','zero'].map(k=>{
        const s = scores.trust.bands[k]
        return [String(s.probes),ratio(s.green_failed,s.green),ratio(s.red_passed,s.red),String(s.unknown)]
      }))
      const evidence = await page.locator('article').evaluateAll(list => list.map(el => ({
        id:el.querySelector('a').textContent.trim().split(' ')[0],state:el.dataset.state,
        notes:[...el.querySelectorAll('.observation p')].map(node=>node.textContent),
        flags:[el.dataset.before,el.dataset.after,el.dataset.five,el.dataset.seven],
        weights:[...el.querySelectorAll('.judge [data-weight]')].map(el=>Number(el.querySelector('b').textContent)),
        sources:[...el.querySelectorAll('.judge li code')].map(el=>el.textContent),
        probes:[...el.querySelectorAll('.trial pre,.contract pre,.judge pre')].map(node=>node.textContent)
      })))
      assert.deepEqual(evidence,rows.map(r => ({
        id:r.id,state:r.transition,
        notes:r.diagnostic ? ['observation','hypothesis','action'].map(k=>r.diagnostic[k]) : [],
        flags:[r.old_misses,r.new_misses,r.new_five,r.new_seven].map(xs=>xs.length?'yes':'no'),
        weights:r.judge.scores||[],
        sources:(r.judge.evidence||[]).flatMap(e=>[e.path+':'+e.start+'–'+e.end,e.sha256]),
        probes:[...(r.execution.probes||[]),...(r.contract.probes||[]),...(r.judge.probes||[])].map(p=>(p.source || '脚本已隐藏').replace(/\r\n?/g,'\n').replace(/^\n/,'')),
      })))
      for (const [status,n] of Object.entries(scores.paired.transitions)) {
        await page.locator('button[data-state="'+status+'"]').click()
        assert.equal(await count(),n)
      }
      for (const [k,n] of [['regression',4],['unavailable',1],['other',23]]) {
        await page.locator('button[data-cohort="'+k+'"]').click()
        assert.equal(await count(),n)
        const card = page.locator('article:visible').first()
        await card.locator('summary').click()
        assert(await card.locator('.observation').isVisible())
        await verifyWidth()
      }
      for (const [key,group] of [['before','old_signals'],['after','new_signals']]) {
        await page.locator('button[data-'+key+']').click()
        assert.equal(await count(),scores[group].affected)
      }
      await page.locator('#before').selectOption('yes')
      assert.equal(await count(),scores.old_miss_cohort.repeated)
      await page.locator('#reset').click()
      for (const key of ['five','seven']) {
        await page.locator('#'+key).selectOption('yes')
        assert.equal(await count(),rows.filter(r=>r['new_'+key].length>0).length)
        await page.locator('#reset').click()
      }
      const sample = rows.find(r=>r.diagnostic?.group === 'regression')
      await page.locator('#category').selectOption(sample.diagnostic.category)
      await page.locator('#project').selectOption(sample.project)
      assert.equal(await count(),rows.filter(r=>r.diagnostic?.category===sample.diagnostic.category&&r.project===sample.project).length)
      await page.locator('#reset').click()
      await page.locator('#find').fill('NO_MATCH__0000')
      assert.equal(await count(),0)
      assert(await page.locator('#empty').isVisible())
      await page.locator('#reset').click()
      assert.equal(await count(),100)
      console.log('comparison',width,'three/five/seven greens, trust, first runs, source evidence, filters and layout OK')
    }
    assert.deepEqual(errors,[])
  } finally { await browser.close() }
}
main().catch(e => { console.error(e.message.slice(0,1500)); process.exitCode=1 })
