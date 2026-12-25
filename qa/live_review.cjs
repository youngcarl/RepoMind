// Only for a disposable RepoMind team and an explicitly selected synthetic acceptance task.
// node qa/live_review.cjs http://127.0.0.1:PORT OUT_DIR TASK_ID  (REPOMIND_QA_REVIEWER in env)
const { chromium } = require('playwright-core')
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')

let stage = 'input'
async function main() {
  const [origin, out, id] = process.argv.slice(2)
  const token = process.env.REPOMIND_QA_REVIEWER
  delete process.env.REPOMIND_QA_REVIEWER
  assert(token && out && /^[a-f0-9]{32}$/.test(id))
  assert(/^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/.test(origin) && new URL(origin).origin === origin)
  const endpoint = origin + '/api/tasks/' + id
  const target = path.join(out, 'review.zip')
  await fs.mkdir(out, {recursive:true})
  assert(!(await fs.readdir(out)).some(name => name.toLowerCase() === 'review.zip'))
  stage = 'task'
  const response = await fetch(endpoint, {redirect:'error', headers:{Authorization:'Bearer ' + token}})
  assert.equal(response.status, 200)
  const task = await response.json()
  assert(task.id === id && task.mode === 'remote' && task.status === 'pending_review')
  assert(task.diff && task.checks.length)
  const patch = createHash('sha256').update(task.diff).digest('hex')
  const oss = process.env.REPOMIND_QA_OSS_PATCH
  delete process.env.REPOMIND_QA_OSS_PATCH
  if (oss) {
    // The built-in demo runner never executes imports. A separate, offline
    // full-checkout run must have verified exactly this digest before review.
    assert.equal(oss, patch)
    assert.deepEqual(task.checks.map(c => c.status), ['passed','passed','passed','skipped'])
    assert.equal(task.checks[3].name, '容器测试')
  } else assert(task.checks.every(c => c.status === 'passed'))
  const route = new URLSearchParams({repo:task.repo_id,page:'task',task:id,tab:'diff'})
  stage = 'browser'
  // Never pass a worker's provider credentials to the browser process.
  const allowed = new Set([
    'USERPROFILE','PATH','SYSTEMROOT','LOCALAPPDATA','PROGRAMFILES','PROGRAMFILES(X86)',
    'TEMP','TMP','HOMEDRIVE','HOMEPATH','COMSPEC','APPDATA','SYSTEMDRIVE','HOME','LANG',
  ])
  const env = Object.fromEntries(Object.entries(process.env).filter(([k])=>allowed.has(k.toUpperCase())))
  const browser = await chromium.launch({channel:process.env.QA_BROWSER || 'chrome',headless:true,env})
  try {
    const page = await browser.newPage({acceptDownloads:true,serviceWorkers:'block'})
    page.setDefaultTimeout(18000)
    let blocked = 0, submitted = 0
    await page.context().route('**/*', route => {
      const req = route.request()
      if (new URL(req.url()).origin === origin) {
        if (req.method() === 'GET') return route.continue()
        if (req.method() === 'POST' && req.url() === endpoint + '/review' && !submitted) {
          const decision = req.postDataJSON()
          if (decision.decision === 'approve' && decision.patch_sha256 === patch) {
            submitted++
            return route.continue()
          }
        }
      }
      blocked++
      return route.abort()
    })
    page.on('pageerror', () => blocked++)
    const button = name => page.getByRole('button',{name,exact:true})
    stage = 'login'
    await page.goto(origin + '/#' + route)
    await page.getByLabel('访问密钥').fill(token)
    await button('登录').click()
    stage = 'evidence'
    const [proof] = await Promise.all([page.waitForResponse(endpoint + '/evidence'),button('变更依据').click()])
    const data = await proof.json()
    assert(data.status === 'recorded' && data.mode === 'remote' && data.task_id === id)
    assert(data.patch_sha256 === patch && data.hunks.length && data.windows.length)
    const modal = page.getByRole('dialog')
    await modal.getByRole('status').filter({hasText:'远程登记'}).waitFor()
    await modal.locator('summary').filter({hasText:'完整摘要'}).click()
    await modal.getByText(patch,{exact:true}).waitFor()
    await modal.getByText(data.revision,{exact:true}).waitFor()
    await page.keyboard.press('Escape')
    await modal.waitFor({state:'hidden'})
    stage = 'approve'
    await button('评审变更').click()
    await modal.getByText(/无待解决项/).waitFor()
    await modal.getByLabel('评审意见').fill(oss ? '开源评测 · 独立容器验证通过，自动核对补丁摘要。不代表人工评审。' : '合成验收 · 自动核对任务、变更依据与补丁摘要；仅测试审批链路，不代表人工业务验收。')
    await button('通过').click()
    assert.equal(blocked,0)
    const [decision] = await Promise.all([page.waitForResponse(endpoint + '/review'),button('确认通过').click()])
    const approved = await decision.json()
    assert(approved.id === id && approved.status === 'approved' && approved.review.actor !== task.requested_by)
    assert.equal(approved.review.patch_sha256,patch)
    assert.equal(approved.review.base_revision,data.revision)
    stage = 'download'
    const [download] = await Promise.all([page.waitForEvent('download'),button('下载交付包').click()])
    assert.equal(download.suggestedFilename(),'repomind-' + id + '-handoff.zip')
    const file = await download.path()
    assert((await fs.stat(file)).size > 0 && blocked === 0 && submitted === 1)
    await fs.copyFile(file,target,fs.constants.COPYFILE_EXCL)
    console.log(JSON.stringify({ok:true,approval:oss ? 'oss-automated' : 'synthetic',hunks:data.hunks.length,windows:data.windows.length}))
  } finally {await browser.close()}
}
main().catch(() => {
  // Playwright errors can include the credential passed to fill(); never echo them.
  console.error('Review QA failed at ' + stage)
  process.exitCode = 1
})
