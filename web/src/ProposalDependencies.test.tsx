import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  ApiContext,
  createApi,
  type Repo,
  type Task,
  type CallImpact,
  type TestAudit,
  type ProposalDelta,
  type DependencyDelta,
} from './api'
import { TaskView } from './TaskView'
import { validCallImpact } from './CallReview'
import { validTestChanges } from './TestChanges'
import { matchesProposal } from './ProposalReport'
import { parseDiff } from './diff'

const webcrypto = (await vi.importActual<{ webcrypto: Crypto }>('node:crypto')).webcrypto
const changed = 'app/定价.py',
  created = 'app/helper.py',
  other = 'core.py',
  before = 'legacy.py'
const repo: Repo = {
  id: 'app',
  name: 'Store',
  sample: false,
  revision: 'a'.repeat(64),
  created_at: '2026-01-01',
  symbols: 2,
  edges: [],
  files: [changed, created, other, before].map((path) => ({ path, lines: 1, language: 'python' })),
}
const task: Task = {
  id: 'proposal+id',
  repo_id: repo.id,
  status: 'pending_review',
  mode: 'remote',
  model: 'fixture',
  prompt: '调整金额规则',
  requested_by: 'Dev',
  created_at: '2026-01-02',
  updated_at: '2026-01-02',
  refs: [],
  plan: [],
  checks: [],
  summary: '',
  review: null,
  error: null,
  usage: { calls: 2, input_tokens: 0, output_tokens: 0 },
  diff: [
    '--- a/' + changed,
    '+++ b/' + changed,
    '@@ -1 +1 @@',
    '-import legacy',
    '+import core',
    '--- a/' + created,
    '+++ b/' + created,
    '@@ -1 +1 @@',
    '-pass',
    '+import core',
    '',
  ].join('\r\n'),
}
const digest = Array.from(
  new Uint8Array(await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(task.diff))),
  (n) => n.toString(16).padStart(2, '0'),
).join('')
const empty: DependencyDelta = { edges: [], edge_count: 0, pair_count: 0, cycles: [], group_count: 0 }
const data: ProposalDelta = {
  task_id: task.id,
  repo_id: repo.id,
  revision: repo.revision,
  patch_sha256: digest,
  candidate_revision: 'b'.repeat(64),
  changed: [created, changed],
  added: {
    edges: [
      { source: changed, target: other },
      { source: created, target: other },
    ],
    edge_count: 2,
    pair_count: 1,
    group_count: 1,
    cycles: [{ size: 2, pairs: 1, loop: [changed, other, changed] }],
  },
  removed: { ...empty, edge_count: 1, edges: [{ source: changed, target: before }] },
}

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: vi.fn(), configurable: true })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function mount(
  reply: () => Response | Promise<Response> = () => Response.json(data),
  discussion: string | null = digest,
) {
  const source = vi.fn()
  const requests: { url: string; opts: RequestInit }[] = []
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    if (url.endsWith('/threads'))
      return discussion
        ? Response.json({ revision: 0, threads: [], patch_sha256: discussion })
        : new Response('', { status: 503 })
    if (url.endsWith('/snapshot')) return Response.json({ repo: null, derivation: null })
    requests.push({ url, opts })
    return reply()
  })
  const api = createApi({ key: 'test-only' }, () => {})
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = (current: Task) => (
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <TaskView
          task={current}
          repo={repo}
          repos={[repo]}
          tab="diff"
          openSource={source}
          review={vi.fn()}
          inspectContext={vi.fn()}
          act={vi.fn()}
          switchTab={vi.fn()}
          openTask={vi.fn()}
          snapshots={{ browse: vi.fn(), task: vi.fn(), compare: vi.fn(), created: vi.fn() }}
          session={{
            actor: 'QA',
            role: 'reviewer',
            workspace: 'Lab',
            remote_enabled: true,
            verification_enabled: false,
            demo: false,
            model: null,
          }}
        />
      </ApiContext.Provider>
    </QueryClientProvider>
  )
  const rendered = render(view(task))
  const user = userEvent.setup()
  const open = () => user.click(screen.getByRole('button', { name: '检查提案依赖' }))
  return { user, open, source, requests, update: (next: Task) => rendered.rerender(view(next)) }
}
const region = (name: string) => within(screen.getByRole('region', { name }))

const loc = { start: 1, end: 1, assertions: 2 }
const weakened = {
  path: changed,
  name: 'Shop.test_checkout',
  before: loc,
  after: { ...loc, assertions: 1 },
  signals: ['fewer_assertions', 'trivial_added'],
}
const normal = { path: created, name: 'test_standard', before: null, after: loc, signals: [] }
const audit: TestAudit = {
  task_id: task.id,
  repo_id: repo.id,
  revision: repo.revision,
  patch_sha256: digest,
  candidate_revision: data.candidate_revision,
  changed: data.changed,
  omitted: 0,
  unparsed: [],
  items: [normal, weakened],
}
const auditButton = () => screen.getByRole('button', { name: '测试变更审查' })

it('only fetches test review on demand and groups signals separately from a neutral addition', async () => {
  const { user, source, requests } = mount(() => Response.json(audit))
  expect(requests).toHaveLength(0)
  auditButton().focus()
  await user.keyboard('{Enter}')
  const report = within(await screen.findByRole('dialog', { name: '测试变更审查' }))
  await report.findByText('断言减少')
  expect(requests.map((r) => r.url)).toEqual(['/api/tasks/proposal%2Bid/test-changes'])
  expect(requests[0].opts.method ?? 'GET').toBe('GET')
  expect(region('审查摘要').getByText(/不代表测试已执行或通过/)).toBeTruthy()
  expect(region('需要关注').getByText(weakened.name)).toBeTruthy()
  expect(region('需要关注').getByText('新增恒真断言或同值比较')).toBeTruthy()
  expect(region('需要关注').getByText('2 个断言')).toBeTruthy()
  expect(region('需要关注').getByText('1 个断言')).toBeTruthy()
  expect(region('其他变更').getByText(normal.name)).toBeTruthy()
  expect(region('其他变更').queryByRole('button', { name: /基准源码/ })).toBeNull()
  await user.click(report.getByRole('button', { name: '基准源码 ' + changed + ' ' + weakened.name }))
  expect(source).toHaveBeenCalledWith({ path: changed, start: 1, end: 1 })
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('reopens the collapsed diff for a neutral added test rather than opening baseline', async () => {
  const { user, source } = mount(() => Response.json({ ...audit, items: [normal] }))
  const file = document.querySelectorAll<HTMLDetailsElement>('details.diff')[1]
  file.open = false
  await user.click(auditButton())
  await screen.findByText('已展示的测试变更中未识别到风险信号。')
  await user.click(
    region('其他变更').getByRole('button', { name: '查看提案变更 ' + created + ' ' + normal.name }),
  )
  expect(document.activeElement).toBe(file.querySelector('summary'))
  expect(file.open).toBe(true)
  expect(source).not.toHaveBeenCalled()
})

it('discards stale test results, allows retry, and calls out ambiguous definitions and excluded syntax errors', async () => {
  let n = 0
  const item = { ...weakened, signals: ['ambiguous', 'removed'], after: null }
  const { user } = mount(() =>
    Response.json(
      n++
        ? { ...audit, unparsed: [created], items: [item] }
        : { ...audit, patch_sha256: 'e'.repeat(64) },
    ),
  )
  await user.click(auditButton())
  await screen.findByText(/测试变更审查与当前任务/)
  expect(screen.queryByText(weakened.name)).toBeNull()
  await user.click(screen.getByRole('button', { name: '重试' }))
  await screen.findByText('同名重复定义')
  expect(screen.getByText(/无法逐一匹配/)).toBeTruthy()
  expect(screen.getByText('测试移除')).toBeTruthy()
  expect(screen.getByText(/1 个文件未能解析/)).toBeTruthy()
  expect(region('审查摘要').getByRole('button', { name: '查看提案变更 ' + created })).toBeTruthy()
})

it('rejects mismatched and malformed function records before enabling navigation', () => {
  const check = (patch: Partial<TestAudit>) =>
    validTestChanges({ ...audit, ...patch }, repo, parseDiff(task.diff))
  expect(check({})).toBe(true)
  expect(check({ items: [] })).toBe(true)
  expect(check({ items: [normal, normal] })).toBe(false)
  expect(check({ omitted: -1 })).toBe(false)
  expect(check({ unparsed: [other] })).toBe(false)
  expect(check({ unparsed: [changed] })).toBe(false)
  for (const patch of [
    { path: other },
    { after: null, before: null },
    { after: { ...loc, end: 7 } },
    { signals: ['not-a-signal'] },
    { signals: ['removed', 'removed'] },
    { before: { ...loc, assertions: -1 } },
    { name: '' },
  ]) {
    expect(check({ items: [{ ...weakened, ...patch }] })).toBe(false)
  }
})

const definition: CallImpact['items'][number] = {
  path: changed,
  name: 'quote',
  before: { line: 1, signature: 'quote(order)' },
  after: { line: 1, signature: 'quote(*, order)' },
  calls: [
    { path: other, line: 1, status: 'incompatible' },
    { path: created, line: 1, status: 'unknown' },
    { path: other, line: 1, status: 'compatible' },
    { path: other, line: 1, status: 'baseline_invalid' },
  ],
  omitted: 0,
}
const impact: CallImpact = { ...audit, items: [definition] }
const callsButton = () => screen.getByRole('button', { name: '调用兼容性' })
const item = () => within(screen.getByRole('article', { name: changed + ' quote' }))

it('compares baseline call sites without collapsing calls sharing a line and opens exact source', async () => {
  const { user, source, requests } = mount(() => Response.json(impact))
  expect(requests).toHaveLength(0)
  callsButton().focus()
  await user.keyboard('{Enter}')
  const modal = within(await screen.findByRole('dialog', { name: '调用兼容性' }))
  await modal.findByText('quote(*, order)')
  expect(requests.map((r) => r.url)).toEqual(['/api/tasks/proposal%2Bid/call-impact'])
  expect(requests[0].opts.method ?? 'GET').toBe('GET')
  expect(new Headers(requests[0].opts.headers).get('Authorization')).toBe('Bearer test-only')
  expect(region('调用摘要').getByText(/动态调用可能遗漏/)).toBeTruthy()
  expect(
    region('调用摘要')
      .getAllByRole('definition')
      .map((dd) => dd.textContent),
  ).toEqual(['1', '2', '1', '1'])
  expect(item().getByText('quote(order)')).toBeTruthy()
  for (const text of ['不兼容', '无法确定', '兼容', '基准已不匹配', '文件有变更'])
    expect(item().getByText(text)).toBeTruthy()
  expect(item().getAllByRole('listitem')).toHaveLength(4)
  await user.click(item().getAllByRole('button', { name: '基准调用 ' + other + ' L1' })[0])
  expect(source).toHaveBeenLastCalledWith({ path: other, start: 1, end: 1 })
  expect(screen.queryByRole('dialog')).toBeNull()
  await user.click(callsButton())
  await screen.findByText('quote(order)')
  await user.click(item().getByRole('button', { name: '基准定义 ' + changed + ' L1' }))
  expect(source).toHaveBeenLastCalledWith({ path: changed, start: 1, end: 1 })
})

it('distinguishes definition from changed caller when focusing proposal files', async () => {
  const { user, source } = mount(() => Response.json(impact))
  const details = document.querySelectorAll<HTMLDetailsElement>('details.diff')
  for (const [index, name] of [
    '查看提案变更 ' + changed + ' quote',
    '查看调用方变更 ' + created,
  ].entries()) {
    details[index].open = false
    await user.click(callsButton())
    await user.click(await screen.findByRole('button', { name }))
    expect(document.activeElement).toBe(details[index].querySelector('summary'))
    expect(details[index].open).toBe(true)
  }
  expect(source).not.toHaveBeenCalled()
})

it('explains removed and async contracts and makes omitted and unparsed data visible', async () => {
  const { user } = mount(() =>
    Response.json({
      ...impact,
      omitted: 3,
      unparsed: [before],
      items: [
        { ...definition, after: null, omitted: 5, calls: [{ path: other, line: 1, status: 'removed' }] },
        { ...definition, name: 'update', calls: [{ path: other, line: 1, status: 'async_changed' }] },
      ],
    }),
  )
  await user.click(callsButton())
  await screen.findByText('函数已移除')
  expect(screen.getByText('异步约定变化')).toBeTruthy()
  expect(screen.getByText(/另有 3 个未展示/)).toBeTruthy()
  expect(screen.getByText(/另有 5 处基准调用未展示/)).toBeTruthy()
  expect(screen.getByText(/1 个文件未解析/)).toBeTruthy()
})

it('prohibits cross-task results, retries and reports no public signature changes', async () => {
  let first = true
  const { user } = mount(() =>
    Response.json(first ? { ...impact, task_id: 'other' } : { ...impact, items: [] }),
  )
  await user.click(callsButton())
  await screen.findByText(/调用兼容性与当前任务/)
  expect(screen.queryByText('quote(order)')).toBeNull()
  first = false
  await user.click(screen.getByRole('button', { name: '重试' }))
  await screen.findByText('未发现公开顶层函数的签名变更。')
})

it('validates call report paths, stage lines, limits and status consistency', () => {
  const valid = (extra: Partial<CallImpact>) =>
    validCallImpact({ ...impact, ...extra }, repo, parseDiff(task.diff))
  expect(valid({})).toBe(true)
  expect(valid({ unparsed: [before] })).toBe(true)
  expect(valid({ unparsed: [changed] })).toBe(false)
  expect(valid({ items: [definition, definition] })).toBe(false)
  expect(valid({ items: Array(61).fill(definition) })).toBe(false)
  const caller = definition.calls[0]
  const invalid: Partial<typeof definition>[] = [
    { name: '' },
    { path: other },
    { before: { line: 0, signature: 'invalid' } },
    { after: { line: 10, signature: 'bad' } },
    { after: null },
    { omitted: -1 },
    { calls: Array(31).fill(caller) },
    { calls: [{ ...caller, path: 'missing.py' }] },
    { calls: [{ ...caller, line: 2 }] },
    { calls: [{ ...caller, status: 'removed' }] },
  ]
  for (const bad of invalid) expect(valid({ items: [{ ...definition, ...bad }] })).toBe(false)
})

it('requests exact patch bytes on demand without normalizing CRLF; opens and focuses the right collapsed diff', async () => {
  const { user, open, requests, source } = mount()
  const second = document.querySelectorAll<HTMLDetailsElement>('details.diff')[1]
  second.open = false
  expect(requests).toHaveLength(0)
  await open()
  const dialog = within(screen.getByRole('dialog', { name: '提案依赖' }))
  await dialog.findByText(data.candidate_revision)
  expect(dialog.getByText(digest)).toBeTruthy()
  expect(dialog.getByText(/不代表评审通过/)).toBeTruthy()
  expect(requests.map((r) => r.url)).toEqual(['/api/tasks/proposal%2Bid/dependencies'])
  expect(requests[0].opts.method ?? 'GET').toBe('GET')
  expect(new Headers(requests[0].opts.headers).get('Authorization')).toBe('Bearer test-only')
  await user.click(region('新增导入').getByRole('button', { name: '查看提案变更 ' + created }))
  expect(second.open).toBe(true)
  expect(document.activeElement).toBe(second.querySelector('summary'))
  expect(second.scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
  expect(source).not.toHaveBeenCalled()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('distinguishes proposed changes from unchanged dependencies and baseline removals', async () => {
  const { user, open, source } = mount()
  await open()
  await screen.findByText(data.candidate_revision)
  expect(region('新增循环').getAllByRole('button', { name: '查看提案变更 ' + changed })).toHaveLength(2)
  await user.click(region('新增循环').getByRole('button', { name: '基准源码 ' + other }))
  expect(source).toHaveBeenLastCalledWith({ path: other, start: 0, end: 0 })
  await open()
  await screen.findByText(data.candidate_revision)
  await user.click(region('移除导入').getByRole('button', { name: '基准源码 ' + changed }))
  expect(source).toHaveBeenLastCalledWith({ path: changed, start: 0, end: 0 })
})

it('rejects an unrelated hash even if threads are unavailable and recovers to no changes', async () => {
  let first = true
  const { user, open } = mount(
    () =>
      Response.json(
        first ? { ...data, patch_sha256: 'c'.repeat(64) } : { ...data, added: empty, removed: empty },
      ),
    null,
  )
  await open()
  const dialog = within(screen.getByRole('dialog', { name: '提案依赖' }))
  await dialog.findByText(/提案依赖与当前任务/)
  expect(dialog.queryByText(data.candidate_revision)).toBeNull()
  first = false
  await user.click(dialog.getByRole('button', { name: '重试' }))
  await dialog.findByText('未发现静态导入或循环关系变化。')
})

it('does not expose proposal results from a stale discussion digest', async () => {
  const { open } = mount(() => Response.json(data), 'd'.repeat(64))
  await open()
  await screen.findByText(/提案依赖与当前讨论/)
  expect(screen.queryByText(data.candidate_revision)).toBeNull()
})

it('reports unavailable Web Crypto before querying or exposing any candidate', async () => {
  vi.stubGlobal('crypto', {})
  const { open, requests } = mount()
  await open()
  await screen.findByText(/HTTPS 或 localhost/)
  expect(requests).toEqual([])
  expect(screen.queryByText(data.candidate_revision)).toBeNull()
})

it('aborts the request when the displayed patch changes and only enables reviewable proposals', async () => {
  let finish!: (value: Response) => void
  const { open, requests, update } = mount(
    () =>
      new Promise<Response>((resolve) => {
        finish = resolve
      }),
  )
  await open()
  await waitFor(() => expect(requests).toHaveLength(1))
  update({ ...task, diff: task.diff.replace('legacy', 'legacy_v2') })
  expect(requests[0].opts.signal?.aborted).toBe(true)
  await act(async () => {
    finish(Response.json(data))
  })
  expect(screen.queryByRole('dialog')).toBeNull()
  const trigger = () => screen.queryByRole('button', { name: '检查提案依赖' })
  for (const status of ['approved', 'rejected', 'failed', 'running', 'cancelled', 'queued'] as const) {
    update({ ...task, status })
    expect(!!trigger()).toBe(status === 'approved' || status === 'rejected')
  }
  update({ ...task, diff: '' })
  expect(trigger()).toBeNull()
})

it('blocks stale task, base, file sets, paths on the wrong side and invalid delta metadata', () => {
  const input = { task, repo, patches: parseDiff(task.diff) }
  expect(matchesProposal(data, input, digest)).toBe(true)
  const changes: Partial<ProposalDelta>[] = [
    { task_id: 'other' },
    { repo_id: 'another' },
    { revision: '0'.repeat(64) },
    { candidate_revision: 'bad' },
    { candidate_revision: repo.revision },
    { removed: { ...empty, edge_count: 1, edges: [{ source: other, target: changed }] } },
    { changed: [changed, created] },
    { changed: [changed] },
    { changed: [changed, changed] },
    { removed: data.added },
    { added: { ...data.added, edge_count: 0 } },
    { added: { ...empty, edge_count: 1, edges: [{ source: changed, target: 'missing.py' }] } },
  ]
  for (const change of changes)
    expect(matchesProposal({ ...data, ...change }, input, digest)).toBe(false)
})
