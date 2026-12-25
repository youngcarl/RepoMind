// Cross-check the offline comparison against its paired JSON. No requests or external assets.
const assert = require('node:assert/strict')
const {readFile} = require('node:fs/promises')
const {resolve} = require('node:path')
const {pathToFileURL} = require('node:url')
const {chromium} = require('playwright-core')

async function check(page, data, width, file) {
  await page.setViewportSize({width,height:850})
  await page.goto(pathToFileURL(file).href)
  const count = () => page.locator('article:visible').count()
  const fit = async () => assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  const table = (id) => page.locator(id+' tbody tr').evaluateAll(rows =>
    rows.map(r => [...r.cells].map(c => c.textContent.trim().replaceAll(',',''))))
  const cards = data.results
  assert.equal(await count(),100)
  await fit()
  const runs=['v58_first','v59_first','v60_first','v61_first','v62_first','v63_first','old_first','new_first']
  assert.deepEqual(await table('#runs'),runs.map((k,i)=>{
    const b=data[k],u=b.total_usage
    return ['.'+(58+i), b.delivered, b.first_edit_deliveries, b.failed, b.unavailable, b.repairs,
      u.reported_calls+' / '+u.calls,u.input_tokens,u.output_tokens].map(String)
  }))
  const rates=await table('#signals')
  assert.equal(rates.length,6)
  for(const [i,key] of ['old_signals','new_signals'].entries()){
    const m=data[key], pre=i?'':'old_'
    const stats=[{...m,graded:m.green,passed:m.green-m.green_failed},data[pre+'extra_signals'].five_green,data[pre+'judge_signals'].seven_green]
    stats.forEach((r,j)=>{
      const cells=rates[3*i+j]
      assert.deepEqual(cells.slice(0,6),['.'+(64+i),3+2*j,r.graded,r.passed,r.independent,r.upstream].map(String))
      assert.equal(cells[6].split(' · ')[0],r.graded?(r.independent+r.upstream)+'/'+r.graded:'无可比轮次')
    })
  }
  const metrics=await page.locator('#policy [data-metric]').evaluateAll(xs=>xs.map(x=>[x.dataset.metric,Number(x.querySelector('b').textContent)]))
  const {reasons,...expected}=data.new_first.policy
  assert.deepEqual(Object.fromEntries(metrics),expected)
  const policy=await table('#policy')
  const labels=Object.keys(reasons).sort()
  assert.equal(policy.length,labels.length+6)
  for(const [i,k] of labels.entries()){
    const row=data.policy_signals.reasons[k]||{}
    assert.deepEqual(policy[i],[k,reasons[k],row.graded||0,row.passed||0,row.independent||0,row.upstream||0].map(String))
  }
  for(const [i,k] of ['limit_case','alternate','roundtrip'].entries()){
    const b=data.policy_signals.channels[k]
    assert.deepEqual(policy[labels.length+i].slice(1).map(Number),
      [b.trusted,b.green,b.green_failed,b.red,b.red_passed,b.unknown])
  }
  for(const [i,k] of ['extra_pass','extra_red','extra_unknown'].entries()){
    const b=data.policy_signals.seven_green[k]
    assert.deepEqual(policy[labels.length+3+i].slice(1).map(Number),
      [b.graded,b.passed,b.independent,b.upstream])
  }
  const details=await page.locator('article').evaluateAll(xs=>xs.map(x=>({
    id:x.querySelector('a').textContent.trim().split(' ')[0],state:x.dataset.state,
    notes:[...x.querySelectorAll('.observation p')].map(n=>n.textContent),
    scripts:[...x.querySelectorAll('.policy pre')].map(n=>n.textContent),
    weights:x.querySelector('.weights')?.textContent||''
  })))
  assert.deepEqual(details,cards.map(r=>({
    id:r.id,state:r.transition,
    notes:r.diagnostic?['observation','hypothesis','action'].map(k=>r.diagnostic[k]):[],
    scripts:(r.policy.probes||[]).map(p=>(p.source||'脚本已隐藏').replace(/\r\n?/g,'\n').replace(/^\n/,'')),
    weights:(r.policy.weights||[]).join('、')
  })))
  for(const [key,n] of Object.entries(data.paired.transitions)){
    await page.locator('button[data-state="'+key+'"]').click()
    assert.equal(await count(),n)
  }
  for(const [key,n] of [['regression',2],['unavailable',1],['other',23]]){
    await page.locator('button[data-cohort="'+key+'"]').click()
    assert.equal(await count(),n)
    const card=page.locator('article:visible').first()
    await card.locator('summary').click()
    assert(await card.locator('.observation').isVisible())
    await fit()
  }
  await page.locator('#reset').click()
  const flags={before:'old_misses',after:'new_misses',five:'new_five',prevseven:'old_seven',seven:'new_seven',swap:'policy_swaps',red:'policy_red'}
  for(const [field,key] of Object.entries(flags)){
    await page.selectOption('#'+field,'yes')
    assert.equal(await count(),cards.filter(r=>r[key].length>0).length)
    await page.locator('#reset').click()
  }
  await page.fill('#find','NO_MATCH_000000')
  assert.equal(await count(),0)
  assert(await page.locator('#empty').isVisible())
  await page.locator('#reset').click()
  assert.equal(await count(),100)
  console.log(width,'first runs, policy decisions, probes, filters and width OK')
}

async function main(){
  const prefix=resolve(process.argv[2])
  const data=JSON.parse(await readFile(prefix+'.json','utf8'))
  assert.deepEqual(data.versions,['1.1.64','1.1.65'])
  assert.equal(data.new_first.profile,'policy-v11')
  const allow=['PATH','HOME','USERPROFILE','WINDIR','SYSTEMROOT','TEMP','TMP','APPDATA','LOCALAPPDATA','SYSTEMDRIVE','LANG']
  const env=Object.fromEntries(allow.filter(k=>process.env[k]).map(k=>[k,process.env[k]]))
  const browser=await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true,env})
  try{
    const page=await browser.newPage({offline:true})
    const errors=[]
    page.on('pageerror',e=>errors.push(e.name))
    page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('external request')})
    for(const width of [1280,390]) await check(page,data,width,prefix+'.html')
    assert.deepEqual(errors,[])
  }finally{await browser.close()}
}
main().catch(e=>{console.error(e.message.slice(0,1300));process.exitCode=1})
