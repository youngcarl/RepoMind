// Offline paired report QA. Verify critic decisions, ledgers and coverage.
const assert = require('node:assert/strict')
const {readFile} = require('node:fs/promises')
const {resolve} = require('node:path')
const {pathToFileURL} = require('node:url')
const {chromium} = require('playwright-core')

async function check(page, data, width, path) {
  await page.setViewportSize({width, height:840})
  await page.goto(pathToFileURL(path).href)
  const visible=()=>page.locator('article:visible').count()
  const fit=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  const table=async id=>page.locator(id+' tbody tr').evaluateAll(xs=>xs.map(x=>
    [...x.cells].map(c=>c.textContent.trim().replaceAll(',',''))))
  assert.equal(await visible(),100)
  await fit()
  const rows=data.results, summary=data.new_first.critic, quality=data.critic_signals
  const meta=await page.locator('#critic [data-metric]').evaluateAll(xs=>xs.map(x=>
    [x.dataset.metric, Number(x.querySelector('b').textContent)]))
  const {usage,combined_usage,reasons,...metrics}=summary
  assert.deepEqual(Object.fromEntries(meta),metrics)
  const ledgers=[data.old_first.total_usage,data.new_first.total_usage,usage,combined_usage]
  assert.deepEqual((await table('#usage')).map(cells=>cells.slice(1).map(Number)),
    ledgers.map(u=>[u.calls,u.reported_calls,u.input_tokens,u.output_tokens]))
  const runs=await table('#runs')
  const keys=['v58_first','v59_first','v60_first','v61_first','v62_first','v63_first','v64_first','old_first','new_first']
  assert.deepEqual(runs,keys.map((k,i)=>{
    const r=data[k],u=k==='new_first'?combined_usage:r.total_usage
    return ['.'+(58+i),r.delivered,r.first_edit_deliveries,r.failed,r.unavailable,r.repairs,
      u.reported_calls+' / '+u.calls,u.input_tokens,u.output_tokens].map(String)
  }))
  const stats=await table('#critic')
  const labels=Object.keys(reasons).sort()
  const outcomes=s=>[s?.graded||0,s?.passed||0,s?.independent||0,s?.upstream||0]
  assert.equal(stats.length,labels.length+8)
  for(const [i,k] of labels.entries()){
    assert.deepEqual(stats[i].slice(1).map(Number),[reasons[k],...outcomes(quality.reasons[k])])
  }
  for(const [i,k] of ['overreach','omission','alternative','interaction'].entries()){
    const c=quality.channels[k]
    assert.deepEqual(stats[labels.length+i].slice(1).map(Number),[c.controls,c.prior,c.winner,c.winner_passed])
  }
  for(const [i,k] of ['strong','advisory','quiet','unknown'].entries()){
    assert.deepEqual(stats[labels.length+4+i].slice(1).map(Number),outcomes(quality.winners[k]))
  }
  const cards=await page.locator('article').evaluateAll(list=>list.map(card=>({
    id:card.querySelector('a').textContent.trim().split(' ')[0],
    state:card.dataset.state,cohort:card.dataset.cohort,
    notes:[...card.querySelectorAll('.observation p')].map(el=>el.textContent),
    probes:[...card.querySelectorAll('.critic pre')].map(el=>el.textContent),
    target:card.querySelector('.critic code')?.textContent
  })))
  assert.deepEqual(cards,rows.map(r=>({
    id:r.id,state:r.transition,cohort:r.diagnostic?.group||r.cohort||'',
    notes:r.diagnostic?['observation','hypothesis','action'].map(k=>r.diagnostic[k]):[],
    probes:(r.critic.probes||[]).map(p=>(p.source||'脚本已隐藏').replace(/\r\n?/g,'\n').replace(/^\n/,'')),
    target:r.critic.status?r.critic.target||'无':undefined
  })))
  assert.equal(cards.filter(x=>x.notes.length).length,25)
  for(const [state,n] of Object.entries(data.paired.transitions)){
    await page.locator('button[data-state="'+state+'"]').click()
    assert.equal(await visible(),n)
  }
  for(const [k,n] of [['regression',2],['unavailable',5],['other',23]]){
    await page.locator('button[data-cohort="'+k+'"]').click()
    assert.equal(await visible(),n)
    const card=page.locator('article:visible').first()
    await card.locator('summary').click()
    assert.equal(await card.locator('.observation').isVisible(),k!=='unavailable')
    await fit()
  }
  await page.locator('#reset').click()
  const fields={alert:'critic_alerts',strong:'critic_strong',moved:'critic_swaps',swap:'policy_swaps',
    before:'old_misses',after:'new_misses',prevseven:'old_seven',seven:'new_seven'}
  for(const [id,key] of Object.entries(fields)){
    await page.selectOption('#'+id,'yes')
    assert.equal(await visible(),rows.filter(r=>r[key].length).length)
    await page.locator('#reset').click()
  }
  await page.fill('#find','IMPOSSIBLE_MATCH__NO_CASE')
  assert.equal(await visible(),0)
  assert(await page.locator('#empty').isVisible())
  await page.locator('#reset').click()
  assert.equal(await visible(),100)
  console.log(width,'critic, ledgers, coverage and filters OK')
}

async function main(){
  const prefix=resolve(process.argv[2])
  const data=JSON.parse(await readFile(prefix+'.json','utf8'))
  assert.deepEqual(data.versions,['1.1.65','1.1.66'])
  assert.equal(data.new_first.profile,'critic-v12')
  const allow=['PATH','HOME','USERPROFILE','WINDIR','SYSTEMROOT','TEMP','TMP','APPDATA','LOCALAPPDATA','SYSTEMDRIVE','LANG']
  const env=Object.fromEntries(allow.filter(k=>process.env[k]).map(k=>[k,process.env[k]]))
  const browser=await chromium.launch({channel:process.env.QA_BROWSER||'chrome',headless:true,env})
  try{
    const page=await browser.newPage({offline:true})
    const errors=[]
    page.on('pageerror',e=>errors.push(e.name))
    page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('external request')})
    for(const width of [1280,390])await check(page,data,width,prefix+'.html')
    assert.deepEqual(errors,[])
  }finally{await browser.close()}
}
main().catch(e=>{console.error(e.message.slice(0,1100));process.exitCode=1})
