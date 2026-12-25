import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import { quotaFixture } from './quota-fixture'
import type { Repo, Task, Derivation } from './api'

const at = '2026-01-03T14:20:00Z'
const path = 'shop/checkout.py'
const repo = (id: string): Repo => ({
  id,
  name: 'shop-' + id,
  revision: id.repeat(12),
  sample: false,
  created_at: at,
  files: [{ path, language: 'Python', lines: 1 }],
  edges: [],
  symbols: 0,
})
const base = repo('a'),
  head = repo('b'),
  other = repo('z')
const digest = 'd'.repeat(64)
const task: Task = {
  id: 'task-id-10',
  repo_id: base.id,
  prompt: '优化结算任务逻辑',
  mode: 'demo',
  status: 'approved',
  requested_by: 'Dev',
  created_at: at,
  updated_at: at,
  summary: '',
  refs: [],
  plan: [],
  diff: '--- a/' + path + '\n+++ b/' + path + '\n@@ -1 +1 @@\n-old\n+new\n',
  error: null,
  review: {
    decision: 'approve',
    comment: '已核验',
    actor: 'QA',
    at,
    patch_sha256: digest,
    base_revision: base.revision,
  },
  checks: [],
  model: null,
  usage: { calls: 0, input_tokens: 0, output_tokens: 0 },
}
const edge: Derivation = {
  task_id: task.id,
  base_id: 'a',
  head_id: 'b',
  base_name: base.name,
  head_name: head.name,
  base_revision: base.revision,
  head_revision: head.revision,
  patch_sha256: digest,
  created_at: at,
  created_by: 'Dev',
  changed_paths: [path],
}
const endpoint = '/api/tasks/' + task.id + '/snapshot'
const button = (name: string) => screen.getByRole('button', { name })
const ready = (name: string) => screen.findByRole('button', { name })
const json = (data: unknown, status = 200) => Response.json(data, { status })

function mount({
  hash = '#repo=a&page=task&task=' + task.id,
  demo = true,
  reviewer = false,
  actor = 'Dev',
  legacy = false,
  exists = false,
  historical = false,
  behavior = 'ok',
  approved = true,
  truncated = false,
} = {}) {
  let created = exists
  const calls: { url: string; method: string; body: unknown }[] = []
  const current = {
    ...task,
    status: approved ? 'approved' : 'pending_review',
    review: !approved ? null : legacy ? { ...task.review, patch_sha256: undefined } : task.review,
  }
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const method = init.method || 'GET'
    calls.push({ url, method, body: init.body ? JSON.parse(String(init.body)) : undefined })
    if (url === '/api/session')
      return json({
        workspace: 'Lab',
        actor: reviewer ? 'QA' : actor,
        role: reviewer ? 'reviewer' : 'developer',
        demo,
        remote_enabled: !demo,
        model: 'fixture',
        verification_enabled: false,
      })
    if (url === '/api/quota') return Response.json(quotaFixture)
    if (url === '/api/repos') return json(historical ? [other] : created ? [head, base] : [base])
    if (url === '/api/repos/a') return json(base)
    if (url === '/api/repos/b') return json(head)
    if (url === '/api/tasks') return json([current])
    if (url === '/api/tasks/' + task.id) return json(current)
    if (url.endsWith('/threads')) return json({ patch_sha256: digest, threads: [], revision: 0 })
    if (url === endpoint) {
      if (method === 'POST') {
        if (behavior === 'conflict') return json({ detail: '审批摘要已变化' }, 409)
        created = true
        if (behavior === 'lost') throw new Error('Lost response')
        return json({ repo: head, derivation: edge }, behavior === 'replay' ? 200 : 201)
      }
      if (behavior === 'wrong') return json({ repo: head, derivation: { ...edge, base_id: 'other' } })
      return json(created ? { repo: head, derivation: edge } : { repo: null, derivation: null })
    }
    if (url.endsWith('/lineage')) {
      const child = url.startsWith('/api/repos/b/')
      return json({
        ancestors: child ? [edge] : [],
        children: child ? [] : [edge],
        ancestors_truncated: child && truncated,
        children_truncated: !child && truncated,
      })
    }
    if (url.includes('/source?path='))
      return json({ path, content: url.includes('/b/') ? 'head-content' : 'base-content' })
    if (url === '/api/compare?base=a&head=b')
      return json({
        base,
        head,
        counts: { added: 0, modified: 0, deleted: 0, renamed: 0, unchanged: 1 },
        changes: [],
        before: null,
        after: null,
        tests: [],
      })
    return json({ detail: '仓库不存在或不可访问' }, 404)
  })
  window.history.replaceState(null, '', '/' + hash)
  render(<App />)
  return { user: userEvent.setup(), calls, posts: () => calls.filter((c) => c.method === 'POST') }
}

beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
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

it('requires explicit confirmation, binds both identities and navigates to the immutable result', async () => {
  const { user, calls, posts } = mount()
  await user.click(await ready('生成新快照'))
  const dialog = within(screen.getByRole('dialog', { name: '生成新快照' }))
  expect(dialog.getByText(digest)).toBeTruthy()
  expect(dialog.getByText(base.revision)).toBeTruthy()
  expect(dialog.getByText(/不执行 Git 操作或调用模型/)).toBeTruthy()
  await user.keyboard('{Control>}k{/Control}')
  expect(screen.queryByRole('dialog', { name: '搜索代码' })).toBeNull()
  await user.click(dialog.getByRole('button', { name: '取消' }))
  expect(posts()).toHaveLength(0)
  await user.click(button('生成新快照'))
  await user.click(button('确认生成'))
  await ready('对比生成结果')
  expect(posts()).toEqual([
    { url: endpoint, method: 'POST', body: { base_revision: base.revision, patch_sha256: digest } },
  ])
  expect(calls.filter((c) => c.url === '/api/repos')).toHaveLength(2)
  expect(screen.queryByRole('button', { name: '生成新快照' })).toBeNull()
  expect(screen.queryByRole('button', { name: '新建后续任务' })).toBeNull()
  expect(screen.getByText(/不支持示例回放/)).toBeTruthy()
  await user.click(button('浏览新快照'))
  await screen.findByText('head-content')
  expect(location.hash).toContain('repo=b')
  expect(calls.some((c) => c.url === '/api/repos/b')).toBe(false)
})
it.each(['lost', 'replay'])(
  'recovers an existing result for %s responses without duplicate writes',
  async (behavior) => {
    const { user, posts } = mount({ behavior })
    await user.click(await ready('生成新快照'))
    await user.click(button('确认生成'))
    await user.click(await ready('对比生成结果'))
    await screen.findByRole('region', { name: '快照对比结果' })
    expect(location.hash).toContain('base=a&head=b')
    expect(posts()).toHaveLength(1)
  },
)
it('shows a confirmation conflict and rechecks the status instead of retrying the mutation', async () => {
  const { user, calls, posts } = mount({ behavior: 'conflict' })
  await user.click(await ready('生成新快照'))
  await user.click(button('确认生成'))
  await screen.findByText('审批摘要已变化')
  await waitFor(() =>
    expect(calls.filter((c) => c.url === endpoint && c.method === 'GET')).toHaveLength(2),
  )
  expect(posts()).toHaveLength(1)
  expect(screen.queryByRole('button', { name: '浏览新快照' })).toBeNull()
})
it.each([{ reviewer: true }, { actor: 'Other' }, { legacy: true }])(
  'hides generation controls for $actor $reviewer $legacy',
  async (options) => {
    const { posts } = mount(options)
    await screen.findByText(/仅发起任务的开发者|历史审批未记录补丁摘要/)
    expect(screen.queryByRole('button', { name: '生成新快照' })).toBeNull()
    expect(posts()).toHaveLength(0)
  },
)
it.each([false, true])(
  'offers a non-writing trial alongside existing snapshot actions (reviewer: %s)',
  async (reviewer) => {
    const { user, posts } = mount({ reviewer, exists: true })
    await ready('浏览新快照')
    await user.click(button('跨快照试应用'))
    const dialog = within(await screen.findByRole('dialog', { name: '跨快照试应用' }))
    const selector = dialog.getByRole('combobox', { name: '目标快照' })
    expect(dialog.getByRole('button', { name: '开始试算' }).hasAttribute('disabled')).toBe(true)
    await user.selectOptions(selector, head.id)
    expect(dialog.getByRole('button', { name: '开始试算' }).hasAttribute('disabled')).toBe(false)
    expect(posts()).toHaveLength(0)
    await user.click(dialog.getByRole('button', { name: '关闭' }))
    expect(button('浏览新快照')).toBeTruthy()
  },
)
it('keeps the original pending review free of snapshot requests', async () => {
  const { calls } = mount({ approved: false })
  await ready('评审变更')
  expect(screen.queryByRole('button', { name: '跨快照试应用' })).toBeNull()
  expect(screen.queryByRole('region', { name: '派生快照' })).toBeNull()
  expect(calls.some((c) => c.url === endpoint)).toBe(false)
})
it('never links a stale response from an unrelated task or base', async () => {
  mount({ behavior: 'wrong' })
  await screen.findByText(/生成结果与当前任务或审批记录不一致/)
  expect(screen.queryByRole('button', { name: '浏览新快照' })).toBeNull()
})
it('offers approved results to reviewers and shows only direct children with the proper comparison', async () => {
  const { user, calls } = mount({ reviewer: true, exists: true, truncated: true })
  await ready('浏览新快照')
  await user.click(button('仓库浏览'))
  await user.click(await ready('快照关系'))
  await screen.findByText('直接下游仅展示前 20 条记录。')
  expect(location.hash).toContain('lineage=1')
  expect(button('快照关系').getAttribute('aria-expanded')).toBe('true')
  await user.click(button('对比快照 shop-b'))
  await waitFor(() => expect(calls.some((c) => c.url === '/api/compare?base=a&head=b')).toBe(true))
  window.history.back()
  await screen.findByRole('region', { name: '快照关系' })
  expect(button('快照关系').getAttribute('aria-expanded')).toBe('true')
})
it('loads a historical ancestor outside the repository list and links the correct source task', async () => {
  const { user, calls } = mount({
    hash: '#page=files&repo=b&lineage=1',
    historical: true,
    exists: true,
    truncated: true,
  })
  await screen.findByText('上游来源仅展示前 20 条记录。')
  expect(button('浏览快照 shop-a')).toBeTruthy()
  await user.click(button('查看源任务 #task-id-'))
  await ready('浏览新快照')
  expect(location.hash).toContain('repo=a')
  expect(location.hash).toContain('task=' + task.id)
  expect(calls.filter((c) => c.url === '/api/repos/a' || c.url === '/api/repos/b')).toHaveLength(2)
})
it('hydrates both missing sides of a pinned comparison before requesting the diff', async () => {
  const { calls } = mount({ hash: '#page=compare&base=a&head=b', historical: true })
  await screen.findByRole('region', { name: '快照对比结果' })
  expect(calls.filter((c) => c.url.startsWith('/api/compare')).map((c) => c.url)).toEqual([
    '/api/compare?base=a&head=b',
  ])
})
it('rejects inaccessible snapshots without silently loading a different repository', async () => {
  const { calls } = mount({ hash: '#page=files&repo=absent' })
  await screen.findByText('仓库不存在或不可访问')
  expect(location.hash).toContain('repo=absent')
  expect(calls.filter((c) => c.url === '/api/repos/absent')).toHaveLength(1)
  expect(calls.some((c) => c.url.includes('/source?'))).toBe(false)
})
it('opens a blank composer on the derived snapshot for team developers without submitting anything', async () => {
  const { user, posts } = mount({ exists: true, demo: false })
  await user.click(await ready('新建后续任务'))
  const dialog = within(screen.getByRole('dialog', { name: '新建任务' }))
  expect(dialog.getByText(head.name)).toBeTruthy()
  expect(dialog.queryByRole('button', { name: '示例回放' })).toBeNull()
  expect(dialog.getByRole('button', { name: '提交远程任务' }).hasAttribute('disabled')).toBe(true)
  expect(posts()).toHaveLength(0)
})
