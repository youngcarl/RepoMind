import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { StrictMode } from 'react'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import lab from './decision-lab.json'
import { quotaFixture } from './quota-fixture'
import { example, type Repo, type Task } from './api'

const at = '2026-01-01T00:00:00Z'
const ref = { path: 'shop/pricing.py', start: 2, end: 3, symbol: 'price', snippet: 'return 0' }
const repo: Repo = {
  id: 'snapshot',
  name: 'orbit-shop',
  revision: '12345678',
  sample: true,
  created_at: at,
  files: [
    { path: ref.path, language: 'Python', lines: 3 },
    { path: 'shop/price + tax.py', language: 'Python', lines: 2 },
  ],
  symbols: 1,
  edges: [],
}
const task: Task = {
  id: 'task-id',
  repo_id: repo.id,
  prompt: example,
  status: 'pending_review',
  mode: 'demo',
  created_at: at,
  updated_at: at,
  requested_by: 'Alex',
  summary: '补充边界值用例',
  plan: ['确认需求', '增加测试'],
  refs: [ref],
  diff: '--- a/shop/pricing.py\n+++ b/shop/pricing.py\n@@ -1 +1 @@\n-old\n+<img src=x onerror=bad()>\n',
  checks: [{ name: '容器测试', status: 'skipped', detail: '未启用' }],
  error: null,
  review: null,
  usage: { calls: 0, input_tokens: 0, output_tokens: 0 },
  model: null,
}
const json = (data: unknown, status = 200) => Response.json(data, { status })
function mockApi({
  failed = false,
  privateSpace = false,
  delayTasks = 0,
  archived = false,
  running = false,
  noDiff = false,
  remoteHistory = false,
  missingWindow = false,
} = {}) {
  let current: Task = failed
    ? { ...task, checks: [{ name: '风险扫描', status: 'failed', detail: 'failed' }] }
    : task
  if (remoteHistory) current = { ...current, mode: 'remote', context_digest: 'approved-context' }
  if (noDiff) current = { ...current, status: 'failed', diff: '' }
  if (running) current = { ...current, status: 'running' }
  const calls: { url: string; body: unknown; headers: Headers; signal?: AbortSignal | null }[] = []
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    const headers = new Headers(init.headers)
    const reviewer = headers.get('x-demo-role') === 'reviewer'
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : init.body
    calls.push({ url, headers, body, signal: init.signal })
    if (privateSpace && headers.get('authorization') !== 'Bearer valid-key')
      return json({ detail: 'login' }, 401)
    if (url === '/api/session')
      return json({
        workspace: 'Studio',
        actor: reviewer ? 'Morgan' : 'Alex',
        role: reviewer ? 'reviewer' : 'developer',
        demo: !privateSpace,
        remote_enabled: true,
        model: 'remote-model',
        verification_enabled: false,
      })
    if (url === '/api/quota') return Response.json(quotaFixture)
    if (url === '/api/repos') return json([repo])
    if (url === '/api/tasks' && !init.method) {
      if (delayTasks) await new Promise((resolve) => setTimeout(resolve, delayTasks))
      return json(archived ? [] : [current])
    }
    if (url === '/api/tasks/task-id') return json(current)
    if (url === '/api/context/preview' || url === '/api/tasks/task-id/context')
      return json({
        digest: 'approved-context',
        revision: repo.revision,
        model: 'remote-model',
        provider: 'openai',
        file_count: repo.files.length,
        excluded_paths: [],
        candidate_tests: [],
        import_edges: [],
        inventory: repo.files.map((f) => f.path),
        ...(remoteHistory && {
          pinned_paths: [ref.path],
          pinned_windows: missingWindow
            ? undefined
            : [{ path: ref.path, start: 2, end: 2, text: '    return 0', truncated: true }],
        }),
        evidence: [ref],
        limits: { files: 6, characters: 26000, per_file: 11000 },
      })
    if (url === '/api/repos/snapshot/impact?path=shop%2Fprice%20%2B%20tax.py')
      return json({
        roots: ['shop/price + tax.py'],
        affected: [],
        dependencies: [],
        tests: [],
        unsupported: [],
      })
    if (
      url === '/api/tasks/task-id/impact' ||
      url === '/api/repos/snapshot/impact?path=shop%2Fpricing.py'
    )
      return json({ roots: [ref.path], affected: [], dependencies: [], tests: [], unsupported: [] })
    if (url === '/api/tasks/task-id/threads')
      return json({ revision: 0, patch_sha256: 'test', threads: [] })
    if (url === '/api/tasks/task-id/snapshot') return json({ derivation: null, repo: null })
    if (url === '/api/tasks/task-id/review' && reviewer) {
      current = {
        ...current,
        status: body.decision === 'approve' ? 'approved' : 'rejected',
        review: { ...body, actor: 'Morgan', at },
      }
      return json(current)
    }
    if (url === '/api/tasks' && init.method === 'POST') return json({ detail: '服务暂不可用' }, 503)
    if (url.startsWith('/api/repos/snapshot/search?q=')) return json([ref])
    if (url === '/api/repos/snapshot/source?path=shop%2Fpricing.py')
      return json({ path: ref.path, content: '# test\ndef price():\n    return 0\n' })
    if (url === '/api/tasks/task-id/events')
      return json([{ seq: 1, kind: 'indexed', message: '索引完成', at, paths: [ref.path] }])
    if (url === '/api/tasks/task-id/stream?after=1') {
      const event = { seq: 2, kind: 'verify', message: '正在验证', at, paths: [] }
      return new Response(
        new ReadableStream({
          start(controller) {
            controller.enqueue(
              new TextEncoder().encode('id: 2\ndata: ' + JSON.stringify(event) + '\n\n'),
            )
            init.signal?.addEventListener('abort', () => controller.close(), { once: true })
          },
        }),
        { headers: { 'Content-Type': 'text/event-stream' } },
      )
    }
    throw Error(url)
  })
  vi.stubGlobal('fetch', fetch)
  return calls
}
beforeEach(() => {
  window.history.replaceState(null, '', '/')
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: vi.fn(), configurable: true })
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('opens the newest patch when the task request finishes after the repository request', async () => {
  mockApi({ delayTasks: 100 })
  render(<App />)
  await screen.findByText('1 个文件变更')
  await waitFor(() => expect(window.location.hash).toContain('task=task-id'))
  expect(screen.getByRole('button', { name: '评审变更' })).toBeTruthy()
})

it('loads impact on demand for task and file and returns to a real source view', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  const trigger = await screen.findByRole('button', { name: '影响分析' })
  expect(calls.some((c) => c.url.includes('impact'))).toBe(false)
  await user.click(trigger)
  await user.click(await screen.findByRole('button', { name: '打开源码 shop/pricing.py' }))
  await screen.findByRole('button', { name: '源码' })
  await user.click(screen.getByRole('button', { name: '影响分析' }))
  await screen.findByRole('region', { name: '影响分析结果' })
  expect(calls.filter((c) => c.url.includes('impact')).map((c) => c.url)).toEqual([
    '/api/tasks/task-id/impact',
    '/api/repos/snapshot/impact?path=shop%2Fpricing.py',
  ])
  expect(window.location.hash).toContain('tab=impact')
  await user.click(screen.getByRole('button', { name: '源码' }))
  await waitFor(() => expect(document.querySelector('.source-row')).toBeTruthy())
  expect(window.location.hash).not.toContain('tab=impact')
})
it('does not request impact before a patch exists, including on a pinned impact link', async () => {
  const calls = mockApi({ noDiff: true })
  window.history.replaceState(null, '', '/#repo=snapshot&page=task&task=task-id&tab=impact')
  render(<App />)
  expect((await screen.findByRole('button', { name: '影响分析' })).hasAttribute('disabled')).toBe(true)
  expect(calls.some((c) => c.url.includes('impact'))).toBe(false)
})
it('keeps repository impact mode across files and encodes the path without downloading source', async () => {
  const calls = mockApi()
  window.history.replaceState(null, '', '/#repo=snapshot&page=files&path=shop%2Fpricing.py&tab=impact')
  const user = userEvent.setup()
  render(<App />)
  await screen.findByRole('button', { name: '打开源码 shop/pricing.py' })
  await user.click(screen.getByRole('button', { name: 'shop/price + tax.py' }))
  await screen.findByRole('button', { name: '打开源码 shop/price + tax.py' })
  expect(window.location.hash).toContain('tab=impact')
  expect(calls.some((c) => c.url.includes('/source?'))).toBe(false)
})
it('supports pinned links to tasks older than the list window', async () => {
  const calls = mockApi({ archived: true })
  window.history.replaceState(null, '', '/#repo=snapshot&page=task&task=task-id')
  render(<App />)
  await screen.findByText('1 个文件变更')
  expect(calls.some((c) => c.url === '/api/tasks/task-id')).toBe(true)
})
it('runs one active stream and aborts it when leaving the event tab', async () => {
  const calls = mockApi({ running: true })
  const user = userEvent.setup()
  render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
  await screen.findByText('正在验证')
  const streams = calls.filter((c) => c.url.includes('/stream'))
  expect(streams).toHaveLength(1)
  const signal = streams[0].signal
  expect(signal?.aborted).toBe(false)
  await user.click(screen.getByRole('button', { name: '执行计划' }))
  await screen.findByText('确认需求')
  expect(signal?.aborted).toBe(true)
})
it('navigates from a debounced code search to source', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: /搜索代码/ }))
  await user.type(await screen.findByRole('searchbox'), 'price + total')
  await user.click(
    await within(screen.getByRole('dialog')).findByRole('button', { name: /shop\/pricing.py/ }),
  )
  await waitFor(() => expect(document.querySelectorAll('.highlighted')).toHaveLength(2))
  expect(calls.some((c) => c.url.includes('q=price%20%2B%20total'))).toBe(true)
})
it('shows the real patch as inert text, plan and event detail', async () => {
  mockApi()
  const user = userEvent.setup()
  render(<App />)
  await screen.findByText('1 个文件变更')
  expect(document.querySelector('.diff img')).toBeNull()
  expect(document.querySelector('.row.add')?.textContent).toContain('<img src=x onerror=bad()>')
  await user.click(screen.getByRole('button', { name: '执行计划' }))
  await screen.findByText('确认需求')
  await user.click(screen.getByRole('button', { name: '运行轨迹' }))
  await screen.findByText('索引完成')
})
it('follows a source citation and highlights its exact lines', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '代码上下文' }))
  await user.click(
    await within(screen.getByRole('article')).findByRole('button', { name: /shop\/pricing.py:2/ }),
  )
  await waitFor(() => expect(document.querySelectorAll('.highlighted')).toHaveLength(2))
  expect(calls.at(-1)?.url).toContain('path=shop%2Fpricing.py')
})
it('requires an explicit role switch and review comment to unlock download', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  expect(screen.queryByText('下载补丁')).toBeNull()
  const trigger = await screen.findByRole('button', { name: '评审变更' })
  expect(screen.queryByRole('button', { name: '离线复核' })).toBeNull()
  await user.click(trigger)
  await user.click(await screen.findByRole('button', { name: '切换为评审人' }))
  const dialog = within(await screen.findByRole('dialog', { name: '评审变更' }))
  const approve = dialog.getByRole('button', { name: '确认通过' })
  expect(approve.hasAttribute('disabled')).toBe(true)
  await user.type(dialog.getByRole('textbox'), '人工核验完成')
  await user.click(approve)
  await screen.findByRole('button', { name: '下载补丁' })
  const download = await screen.findByRole('button', { name: '下载交付包' })
  await user.click(screen.getByRole('button', { name: '离线复核' }))
  expect(screen.getByText(/无法生成绑定命令/)).toBeTruthy()
  expect(download.hasAttribute('disabled')).toBe(false)
  expect(screen.queryByRole('button', { name: '复制复核命令' })).toBeNull()
  const review = calls.find((c) => c.url.endsWith('/review'))
  expect(review?.headers.get('x-demo-role')).toBe('reviewer')
  expect(review?.body).toMatchObject({ decision: 'approve', comment: '人工核验完成' })
})
it('does not offer approval when a check failed', async () => {
  mockApi({ failed: true })
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '评审变更' }))
  await user.click(await screen.findByRole('button', { name: '切换为评审人' }))
  const dialog = within(await screen.findByRole('dialog', { name: '评审变更' }))
  expect(dialog.getByRole('button', { name: '通过' }).hasAttribute('disabled')).toBe(true)
  expect(dialog.queryByRole('button', { name: '确认通过' })).toBeNull()
})
it('gates remote submission and preserves the idempotency key on retry', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '新建任务' }))
  await user.click(screen.getByRole('button', { name: '远程 Agent' }))
  const prompt = screen.getByRole('textbox')
  await user.type(prompt, '修复退款逻辑并补充测试')
  const submit = screen.getByRole('button', { name: '提交远程任务' })
  expect(submit.hasAttribute('disabled')).toBe(true)
  await user.click(screen.getByRole('button', { name: '预览外发内容' }))
  await user.click(await screen.findByRole('checkbox', { name: '同意远程外发' }))
  await user.click(submit)
  await screen.findByText('服务暂不可用')
  await user.click(submit)
  await screen.findByText('服务暂不可用')
  const queued = calls.filter((c) => c.url === '/api/tasks' && c.body)
  expect(queued).toHaveLength(2)
  const key = queued[0].headers.get('Idempotency-Key')
  expect(key).toBeTruthy()
  expect(queued[1].headers.get('Idempotency-Key')).toBe(key)
  expect(queued[1].body).toMatchObject({
    context_digest: 'approved-context',
    confirm_remote: true,
    excluded_paths: [],
  })
  await user.type(prompt, '。')
  expect(submit.hasAttribute('disabled')).toBe(true)
})
it('shows a read-only remote task disclosure only on request, never for a replay', async () => {
  const calls = mockApi({ remoteHistory: true })
  const user = userEvent.setup()
  render(<App />)
  const opener = await screen.findByRole('button', { name: '查看外发范围' })
  expect(calls.some((c) => c.url.endsWith('/context'))).toBe(false)
  await user.click(opener)
  const modal = within(screen.getByRole('dialog', { name: '任务外发范围' }))
  await modal.findByRole('region', { name: '任务外发清单' })
  expect(modal.getByRole('region', { name: '固定关注文件' }).textContent).toContain(ref.path)
  await user.click(modal.getByRole('button', { name: '查看固定窗口 ' + ref.path }))
  expect(
    modal.getByRole('region', { name: '固定窗口 ' + ref.path }).querySelector('pre')?.textContent,
  ).toBe('    return 0')
  expect(modal.queryByRole('checkbox')).toBeNull()
  expect(calls.some((c) => c.url === '/api/tasks/task-id/context')).toBe(true)
  expect(calls.some((c) => c.url === '/api/context/preview')).toBe(false)
  await user.click(modal.getByRole('button', { name: '关闭' }))
  cleanup()
  mockApi()
  render(<App />)
  await screen.findByText('1 个文件变更')
  expect(screen.queryByRole('button', { name: '查看外发范围' })).toBeNull()
})
it('refuses incomplete pinned history even when the digest matches', async () => {
  mockApi({ remoteHistory: true, missingWindow: true })
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '查看外发范围' }))
  await screen.findByText(/固定窗口校验失败/)
  expect(screen.queryByRole('region', { name: '任务外发清单' })).toBeNull()
})

it('keeps challenge data blind, read-only and local, then reveals the selected test record and score exactly once', async () => {
  const calls = mockApi()
  const user = userEvent.setup()
  render(<App />)
  await screen.findByText('1 个文件变更')
  const start = await screen.findByRole('button', { name: '评审挑战' })
  await user.click(start)
  const labRoot = screen.getByRole('dialog', { name: '评审挑战' })
  const q = within(labRoot)
  await q.findByRole('region', { name: '候选补丁' })
  const click = (name: string) => user.click(q.getByRole('button', { name }))
  const first = lab.cases[0]
  expect(labRoot.textContent).toContain('不影响审批')
  expect(labRoot.textContent).toContain(first.title)
  expect(q.getByRole('region', { name: '候选补丁' }).textContent).toContain(first.target)
  expect(q.queryByRole('region', { name: '评审结果' })).toBeNull()
  expect(labRoot.textContent).not.toContain(first.example)
  expect(labRoot.textContent).not.toContain(first.lesson)
  expect(labRoot.textContent).not.toContain(first.choices[1].diagnostic)
  expect(q.queryByRole('button', { name: '对照补丁' })).toBeNull()
  const before = calls.length
  await click('退回')
  const feedback = q.getByRole('region', { name: '评审结果' })
  expect(feedback.textContent).toContain('判断正确')
  expect(feedback.textContent).toContain(first.lesson)
  expect(feedback.textContent).toContain(first.example)
  expect(feedback.textContent).toContain('参考评审：退回')
  expect(feedback.textContent).toContain('隐藏测试 3 / 4 通过')
  expect(q.queryByRole('button', { name: '放行' })).toBeNull()
  await click('对照补丁')
  expect(q.getByRole('region', { name: '对照补丁' }).textContent).toContain(first.target)
  expect(feedback.textContent).toContain('参考评审：放行')
  expect(feedback.textContent).toContain('隐藏测试 4 / 4 通过')
  await user.click(q.getByText('运行轨迹'))
  const trace = q.getByText('运行轨迹').closest('details')!
  expect(trace.open).toBe(true)
  expect(trace.textContent).toContain(first.choices[1].diagnostic)
  expect(trace.textContent).toContain('首次编辑：)')
  expect(trace.textContent).toContain('修正 #')
  expect(trace.textContent).toContain(first.choices[1].patch_sha256)
  await click('第 2 题')
  await click('退回')
  expect(q.getByText('判断有误')).toBeTruthy()
  await click('第 1 题')
  expect(q.getByText('判断正确')).toBeTruthy()
  expect(labRoot.textContent).toContain('答对 1 / 5')
  expect(calls.length).toBe(before)
  await click('关闭')
  await user.click(start)
  expect(screen.getByRole('dialog').textContent).toContain('答对 0 / 5')
  expect(screen.queryByRole('region', { name: '评审结果' })).toBeNull()
})
it('opens from demo guide, exposes stage coverage and supports all five decisions and a clean restart', async () => {
  mockApi()
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '使用指南' }))
  await user.click(screen.getByRole('button', { name: '开始评审挑战' }))
  const root = screen.getByRole('dialog', { name: '评审挑战' })
  const q = within(root)
  await q.findByRole('region', { name: '候选补丁' })
  const click = (name: string) => user.click(q.getByRole('button', { name }))
  expect(lab.cases).toHaveLength(5)
  for (const [index, item] of lab.cases.entries()) {
    expect(
      q.getByRole('button', { name: '第 ' + (index + 1) + ' 题' }).getAttribute('aria-pressed'),
    ).toBe('true')
    const proposed = item.choices[0]
    await click(proposed.decision === 'approve' ? '放行' : '退回')
    expect(root.textContent).toContain('答对 ' + (index + 1) + ' / 5')
    expect(root.textContent).toContain(item.lesson)
    if (index !== 4) await click('下一题')
  }
  await user.click(q.getByText('需求引用'))
  const refs = q.getByText('需求引用').closest('details')!
  expect(refs.open).toBe(true)
  expect(refs.textContent).toContain('规划片段未覆盖该符号')
  expect(refs.textContent).toContain('涉及区块')
  expect(root.textContent).toContain('挑战完成')
  await click('重新挑战')
  expect(root.textContent).toContain('答对 0 / 5')
  expect(q.queryByRole('region', { name: '评审结果' })).toBeNull()
  expect(q.getByRole('button', { name: '第 1 题' }).getAttribute('aria-pressed')).toBe('true')
})

it('opens the bundled fixture report safely from the demo guide only', async () => {
  mockApi()
  const user = userEvent.setup()
  render(<App />)
  await user.click(await screen.findByRole('button', { name: '使用指南' }))
  const link = screen.getByRole('link', { name: '查看 Agent 验收报告' })
  expect(link.getAttribute('href')).toBe('/agentbench-openai.html')
  expect(link.getAttribute('target')).toBe('_blank')
  expect(link.getAttribute('rel')).toBe('noopener noreferrer')
  expect(link.textContent).toContain('固定 HTTP 响应回归')
  expect(link.textContent).toContain('隐藏行为测试')
  expect(link.textContent).toContain('不代表模型准确率')
  const lab = screen.getByRole('link', { name: '查看检索实验报告' })
  expect(lab.getAttribute('href')).toBe('/retrieval-lab.html')
  expect(lab.getAttribute('target')).toBe('_blank')
  expect(lab.getAttribute('rel')).toBe('noopener noreferrer')
  expect(lab.textContent).toContain('不代表模型准确率')
})
it('keeps the bundled fixture report out of the team guide', async () => {
  mockApi({ privateSpace: true })
  const user = userEvent.setup()
  render(<App />)
  await user.type(await screen.findByLabelText('访问密钥'), 'valid-key')
  await user.click(screen.getByRole('button', { name: '登录' }))
  await user.click(await screen.findByRole('button', { name: '使用指南' }))
  expect(screen.getByRole('dialog', { name: '工作台指南' })).toBeTruthy()
  expect(screen.queryByRole('link', { name: '查看 Agent 验收报告' })).toBeNull()
  expect(screen.queryByRole('link', { name: '查看检索实验报告' })).toBeNull()
  expect(screen.queryByRole('button', { name: '评审挑战' })).toBeNull()
  expect(screen.queryByRole('button', { name: '开始评审挑战' })).toBeNull()
})
it('accepts a session key only in memory and never adds it to navigation history', async () => {
  const calls = mockApi({ privateSpace: true })
  const user = userEvent.setup()
  render(<App />)
  await user.type(await screen.findByLabelText('访问密钥'), 'valid-key')
  await user.click(screen.getByRole('button', { name: '登录' }))
  await screen.findByText('1 个文件变更')
  expect(calls.at(-1)?.headers.get('authorization')).toEqual('Bearer valid-key')
  expect(window.location.href).not.toContain('valid-key')
  expect(window.localStorage.length).toBe(0)
  expect(window.sessionStorage.length).toBe(0)
})
