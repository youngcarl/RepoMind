import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import type { Task, Session, Repo, RevisionDiff, ContextPreview } from './api'
import { quotaFixture } from './quota-fixture'

const at = '2026-02-01T00:00:00Z'
const oldPrompt = '订单金额满 200 减 20'
const extra = '，补齐退款边界测试'
const comment = '仅此处出现的评审文字 <img src=x>'
const pin = 'shop/price.py',
  hidden = 'shop/secret.py'
const session: Session = {
  actor: 'Dev',
  role: 'developer',
  workspace: 'QA',
  demo: false,
  remote_enabled: true,
  model: 'fixture',
  verification_enabled: false,
}
const repo: Repo = {
  id: 'repo',
  name: 'Shop',
  revision: 'a'.repeat(64),
  sample: true,
  created_at: at,
  edges: [],
  symbols: 2,
  files: [pin, hidden].map((path) => ({ path, language: 'python', lines: 12 })),
}
const parent: Task = {
  id: 'old',
  repo_id: repo.id,
  prompt: oldPrompt,
  status: 'rejected',
  requested_by: 'Dev',
  review: { actor: 'QA', comment, at, decision: 'reject' },
  updated_at: at,
  created_at: at,
  mode: 'remote',
  context_digest: 'b'.repeat(64),
  rejection_digest: 'c'.repeat(64),
  summary: '',
  checks: [],
  usage: { calls: 2, input_tokens: 0, output_tokens: 0 },
  error: null,
  refs: [],
  plan: [],
  model: 'fixture',
  diff: '--- a/shop/price.py\n+++ b/shop/price.py\n@@ -2 +2 @@\n-before\n+old\n',
}
const child: Task = {
  ...parent,
  id: 'child',
  revision_of: parent.id,
  rejection_digest: null,
  prompt: oldPrompt + extra,
  review: null,
  status: 'pending_review',
  created_at: '2026-02-01T01:00:00Z',
  context_digest: 'd'.repeat(64),
  diff: parent.diff.replace('+old', '+after'),
}
const history: ContextPreview = {
  revision: repo.revision,
  digest: parent.context_digest!,
  provider: 'openai',
  model: 'fixture',
  excluded_paths: [hidden],
  pinned_paths: [pin],
  file_count: 2,
  inventory: [pin],
  import_edges: [],
  candidate_tests: [],
  pinned_windows: [{ path: pin, start: 1, end: 1, text: 'before', truncated: true }],
  evidence: [{ path: pin, start: 1, end: 1, snippet: 'before', symbol: '' }],
  limits: { files: 6, per_file: 11000, characters: 26000 },
}
const delta: RevisionDiff = {
  parent_id: parent.id,
  child_id: child.id,
  revision: repo.revision,
  prior_sha256: 'e'.repeat(64),
  current_sha256: 'f'.repeat(64),
  paths: [
    { path: pin, status: 'modified' },
    { path: 'tests/test.py', status: 'added' },
    { path: 'shop/items.py', status: 'retained' },
    { path: 'shop/refunds.py', status: 'dropped' },
  ],
  omitted: false,
  diff: '--- a/shop/price.py\n+++ b/shop/price.py\n@@ -2 +2 @@\n-old\n+<em>after</em>\n',
}
const revise = '/api/tasks/old/revise'
const compare = '/api/tasks/child/revision/diff'
const context = '/api/tasks/old/context'
const preview = '/api/context/preview'
const button = (name: string) => screen.getByRole('button', { name })
const ready = (name: string) => screen.findByRole('button', { name })
type Setup = {
  user?: Partial<Session>
  initial?: Partial<Task>
  stored?: Partial<ContextPreview>
  comparison?: Partial<RevisionDiff>
  behavior?: 'ok' | 'conflict' | 'unknown' | 'wrong-child'
  childPage?: boolean
}
function mount({ user, initial, stored, comparison, behavior = 'ok', childPage = false }: Setup = {}) {
  const person = userEvent.setup()
  const calls: { url: string; body?: Record<string, unknown>; headers: Headers }[] = []
  const attempts = () => calls.filter((c) => c.url === revise)
  let previous = { ...parent, ...initial }
  let created = childPage
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : undefined
    calls.push({ url, body, headers: new Headers(init.headers) })
    if (url === '/api/session') return Response.json({ ...session, ...user })
    if (url === '/api/repos') return Response.json([repo])
    if (url === '/api/quota') return Response.json(quotaFixture)
    // The list can still contain the row before its immutable child link was set.
    if (url === '/api/tasks') return Response.json(created ? [child, previous] : [previous])
    if (url === '/api/tasks/old') return Response.json(previous)
    if (url === '/api/tasks/child') return Response.json(child)
    if (url.endsWith('/threads'))
      return Response.json({
        threads: [],
        revision: 0,
        patch_sha256: url.includes('old') ? delta.prior_sha256 : delta.current_sha256,
      })
    if (url === '/api/tasks/old/events') return Response.json([])
    if (url === context) return Response.json({ ...history, ...stored })
    if (url === '/api/context/coverage')
      return Response.json({ digest: child.context_digest, omitted: 0, items: [] })
    if (url === preview) return Response.json({ ...history, digest: child.context_digest })
    if (url === revise) {
      if (behavior === 'unknown' && attempts().length === 1)
        return Response.json({ detail: '服务暂不可用' }, { status: 503 })
      if (behavior === 'wrong-child')
        return Response.json({ ...child, repo_id: 'another' }, { status: 202 })
      created = true
      if (behavior === 'conflict') {
        previous = { ...previous, revision_id: child.id }
        return Response.json({ detail: '已在其他窗口返修' }, { status: 409 })
      }
      return Response.json(child, { status: 202 })
    }
    if (url === compare) return Response.json({ ...delta, ...comparison })
    throw new Error(url)
  })
  window.history.replaceState(null, '', '/#repo=repo&page=task&task=' + (childPage ? 'child' : 'old'))
  render(<App />)
  const open = async () => {
    await person.click(await ready('发起返修'))
    return (await screen.findByRole('textbox', { name: '任务描述' })) as HTMLTextAreaElement
  }
  const authorize = async () => {
    await person.type(await open(), extra)
    await person.click(button('预览外发内容'))
    await person.click(await screen.findByRole('checkbox', { name: '同意远程外发' }))
  }
  return { calls, attempts, open, authorize, person }
}
beforeEach(() => {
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

const stopped: Partial<Task> = {
  status: 'failed',
  review: null,
  rejection_digest: null,
  diff: '',
  usage: { calls: 1, input_tokens: 1, output_tokens: 1 },
  diagnosis: {
    code: 'context_budget',
    stage: 'edit',
    title: '编辑超限',
    action: '缩小任务范围',
    budget: { limit: 48000, characters: 48001, source_json: 47000, repair_extra: 0, over_by: 1 },
  },
}
const rescopeLabel = '调整范围新建'

it.each([
  { actor: 'Another' },
  { role: 'reviewer' as const },
  { demo: true },
  { remote_enabled: false },
])('exposes no replacement action or old scope for ineligible sessions %j', async (user) => {
  const { calls } = mount({ user, initial: stopped })
  await screen.findByRole('region', { name: '任务诊断' })
  expect(screen.queryByRole('button', { name: rescopeLabel })).toBeNull()
  expect(calls.some((c) => c.url === context)).toBe(false)
})

it.each([
  { context_digest: null },
  { context_digest: 'wrong' },
  { retry_id: 'next' },
  { diagnosis: null },
])('does not offer a new draft for incomplete or superseded stops %j', async (change) => {
  const { calls } = mount({ initial: { ...stopped, ...change } })
  await screen.findByRole('region', { name: '任务诊断' })
  expect(screen.queryByRole('button', { name: rescopeLabel })).toBeNull()
  expect(calls.some((c) => c.url === context)).toBe(false)
})

it.each([
  { digest: 'e'.repeat(64) },
  { revision: 'e'.repeat(64) },
  { excluded_paths: ['foreign'] },
  { excluded_paths: [hidden, hidden] },
  { excluded_paths: [pin] },
  { pinned_paths: [hidden] },
  { pinned_windows: [] },
  { file_count: 3 },
  { inventory: [hidden, pin] },
])('keeps invalid scope %j out of the replacement composer', async (stored) => {
  const { person, calls } = mount({ initial: stopped, stored })
  await person.click(await ready(rescopeLabel))
  const modal = within(await screen.findByRole('dialog', { name: rescopeLabel }))
  await modal.findByRole('alert')
  expect(modal.queryByRole('textbox')).toBeNull()
  expect(calls.filter((c) => c.url === context)).toHaveLength(1)
  expect(calls.some((c) => !!c.body)).toBe(false)
})

it('loads original choices on demand, never old authorization or a revision submission', async () => {
  const { person, calls } = mount({ initial: stopped })
  await ready(rescopeLabel)
  expect(calls.some((c) => c.url === context)).toBe(false)
  await person.click(button(rescopeLabel))
  const field = (await screen.findByRole('textbox', { name: '任务描述' })) as HTMLTextAreaElement
  expect(field.value).toBe(oldPrompt)
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(true)
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  await person.click(button('取消固定 ' + pin))
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(false)
  await person.click(button('调整外发范围'))
  await person.click(button('固定文件 ' + pin))
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(true)
  await person.type(field, '！')
  await person.click(button('预览外发内容'))
  const consent = (await screen.findByRole('checkbox', { name: '同意远程外发' })) as HTMLInputElement
  expect(consent.checked).toBe(false)
  expect(calls.filter((c) => !!c.body).map((c) => c.body)).toEqual([
    { repo_id: repo.id, prompt: oldPrompt + '！', excluded_paths: [hidden], pinned_paths: [pin] },
  ])
})

it('only checks the newly previewed revision and never includes review text or previous authorization', async () => {
  const { person, authorize, calls } = mount()
  await authorize()
  const checks = () => calls.filter((c) => c.url === '/api/context/coverage')
  expect(checks()).toHaveLength(0)
  await person.click(button('检查上下文盲点'))
  await screen.findByText(/未识别到明确点名/)
  expect(checks()[0].body).toEqual({
    repo_id: repo.id,
    prompt: oldPrompt + extra,
    excluded_paths: [hidden],
    pinned_paths: [pin],
    context_digest: child.context_digest,
  })
  expect(button('提交返修').hasAttribute('disabled')).toBe(false)
  await person.click(button('清空固定'))
  expect(screen.queryByRole('region', { name: '上下文盲点' })).toBeNull()
  expect(button('提交返修').hasAttribute('disabled')).toBe(true)
})
it('loads scope on demand, sends only changed requirements after fresh consent and preserves link despite a stale list', async () => {
  const { person, calls, attempts, open } = mount()
  await ready('发起返修')
  expect(calls.filter((c) => c.url === context)).toHaveLength(0)
  const prompt = await open()
  const dialog = within(screen.getByRole('dialog', { name: '发起返修' }))
  expect(prompt.value).toBe(oldPrompt)
  expect(dialog.getByRole('region', { name: '驳回意见' }).textContent).toContain(comment)
  expect(dialog.queryByRole('button', { name: '示例回放' })).toBeNull()
  expect(document.querySelector('dialog img')).toBeNull()
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(true)
  await person.click(button('调整外发范围'))
  expect(button('固定文件 ' + pin).getAttribute('aria-pressed')).toEqual('true')
  expect(
    (dialog.getByRole('checkbox', { name: '排除文件 ' + hidden }) as HTMLInputElement).checked,
  ).toBe(true)
  await person.type(prompt, '   ')
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(true)
  await person.clear(prompt)
  await person.type(prompt, oldPrompt + extra)
  await person.click(button('预览外发内容'))
  const consent = await dialog.findByRole('checkbox', { name: '同意远程外发' })
  expect(button('提交返修').hasAttribute('disabled')).toBe(true)
  await person.click(consent)
  await person.type(prompt, '!')
  expect(dialog.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  await person.type(prompt, '{backspace}')
  await person.click(button('预览外发内容'))
  await person.click(await dialog.findByRole('checkbox', { name: '同意远程外发' }))
  const expected = {
    repo_id: 'repo',
    prompt: oldPrompt + extra,
    excluded_paths: [hidden],
    pinned_paths: [pin],
  }
  expect(calls.filter((c) => c.url === preview).map((c) => c.body)).toEqual([expected, expected])
  expect(attempts()).toHaveLength(0)
  await person.click(button('提交返修'))
  await ready('查看被驳回任务')
  expect(attempts()).toHaveLength(1)
  expect(attempts()[0].headers.get('Idempotency-Key')).toBeTruthy()
  expect(attempts()[0].body).toEqual({
    ...expected,
    mode: 'remote',
    context_digest: child.context_digest,
    confirm_remote: true,
    rejection_digest: parent.rejection_digest,
  })
  expect(calls.some((c) => c.url === compare)).toBe(false)
  await person.click(button('查看被驳回任务'))
  await person.click(await ready('查看返修任务'))
  await ready('查看被驳回任务')
  expect(calls.some((c) => c.url.endsWith('/retry') || (c.url === '/api/tasks' && c.body))).toBe(false)
})
it.each<Setup>([
  { user: { actor: 'Other' } },
  { user: { role: 'reviewer' } },
  { user: { demo: true } },
  { user: { remote_enabled: false } },
  { initial: { mode: 'demo' } },
  { initial: { context_digest: null } },
  { initial: { rejection_digest: null } },
  { initial: { revision_id: 'child' } },
])('blocks revision and skips history for unavailable or unauthorized task %j', async (setup) => {
  const { calls } = mount(setup)
  await ready('评审讨论')
  expect(screen.queryByRole('button', { name: '发起返修' })).toBeNull()
  expect(calls.some((c) => c.url === context)).toBe(false)
})
it.each([
  { digest: 'different' },
  { revision: 'other' },
  { excluded_paths: ['unknown'] },
  { pinned_windows: [] },
])('fails closed if prior exclusions and pins cannot be recovered %j', async (stored) => {
  const { person, calls } = mount({ stored })
  await person.click(await ready('发起返修'))
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '预览外发内容' })).toBeNull()
  expect(calls.filter((c) => c.body)).toHaveLength(0)
})
it('keeps authorization and reuses one idempotency key through an uncertain submission', async () => {
  const { authorize, person, attempts } = mount({ behavior: 'unknown' })
  await authorize()
  await person.click(button('提交返修'))
  await screen.findByText('服务暂不可用')
  await person.click(button('提交返修'))
  await ready('查看被驳回任务')
  expect(attempts()).toHaveLength(2)
  expect(attempts()[1].headers.get('Idempotency-Key')).toBe(attempts()[0].headers.get('Idempotency-Key'))
})
it('refreshes and offers the other window’s revision on conflict', async () => {
  const { person, authorize, attempts } = mount({ behavior: 'conflict' })
  await authorize()
  await person.click(button('提交返修'))
  await screen.findByText('已存在返修任务，请返回查看。')
  await person.click(button('关闭'))
  await ready('查看返修任务')
  expect(attempts()).toHaveLength(1)
})
it('rejects a success response from a different repo', async () => {
  const { person, authorize } = mount({ behavior: 'wrong-child' })
  await authorize()
  await person.click(button('提交返修'))
  await screen.findByText(/返修任务与原任务不匹配/)
  expect(screen.queryByRole('button', { name: '对比返修' })).toBeNull()
})
it('compares proposed results on request for reviewers without exposing download or review controls', async () => {
  const { person, calls } = mount({ childPage: true, user: { role: 'reviewer', actor: 'QA' } })
  await ready('对比返修')
  expect(calls.some((c) => c.url === compare)).toBe(false)
  await person.click(button('对比返修'))
  const dialog = within(screen.getByRole('dialog', { name: '对比返修' }))
  const paths = within(await dialog.findByRole('region', { name: '文件变化' }))
  for (const value of ['保留', '修改', '移除', '新增']) expect(paths.getByText(value)).toBeTruthy()
  const view = dialog.getByRole('region', { name: '提案差异' })
  expect(view.textContent).toContain('<em>after</em>')
  expect(view.querySelector('em')).toBeNull()
  expect(dialog.queryByRole('button', { name: /下载|评审/ })).toBeNull()
  expect(dialog.getByText(delta.prior_sha256)).toBeTruthy()
  expect(dialog.getByText(delta.current_sha256)).toBeTruthy()
  expect(calls.filter((c) => c.url === compare)).toHaveLength(1)
})
it.each([true, false])(
  'distinguishes omitted differences from equivalent proposals: omitted=%s',
  async (omitted) => {
    const { person } = mount({ childPage: true, comparison: { omitted, diff: '' } })
    await person.click(await ready('对比返修'))
    const result = await screen.findByRole('region', { name: '提案差异' })
    expect(result.textContent).toContain(omitted ? '已省略' : '完全相同')
  },
)
it.each([
  { parent_id: 'other' },
  { child_id: 'stale' },
  { revision: 'bad' },
  { current_sha256: '1'.repeat(64) },
])('protects against a mismatched comparison %j', async (comparison) => {
  const { person } = mount({ childPage: true, comparison })
  await person.click(await ready('对比返修'))
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('不符'))
  expect(screen.queryByRole('region', { name: '文件变化' })).toBeNull()
})
