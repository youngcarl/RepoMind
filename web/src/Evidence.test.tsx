import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  ApiContext,
  createApi,
  type Repo,
  type Task,
  type ChangeEvidence,
  type TaskReferences,
  type ReferenceCandidate,
} from './api'
import { TaskView } from './TaskView'
import { Source } from './Code'

const path = 'shop/x.py'
const sha = 'b'.repeat(64)
const repo: Repo = {
  id: 'repo',
  name: 'Shop',
  revision: 'a'.repeat(64),
  created_at: '2026-01-01',
  sample: false,
  files: [{ path, lines: 15, language: 'python' }],
  symbols: 0,
  edges: [],
}
const task: Task = {
  id: 'change+id',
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
  usage: { calls: 3, input_tokens: 0, output_tokens: 0 },
  diff: '--- a/shop/x.py\n+++ b/shop/x.py\n@@ -9,2 +9,2 @@\n context\n-old\n+new\n',
}
const span = {
  path,
  start: 7,
  end: 11,
  start_column: 2,
  end_column: 4,
  characters: 24,
  sha256: 'c'.repeat(64),
  pinned: true,
}
const evidence: ChangeEvidence = {
  task_id: task.id,
  revision: repo.revision,
  mode: task.mode,
  patch_sha256: sha,
  status: 'recorded',
  attempts: 2,
  reason: null,
  windows: [span],
  retrieval: [{ ...span, pinned: false, start: 10, end: 10 }],
  hunks: [
    {
      path,
      index: 1,
      base_start: 9,
      base_lines: 2,
      result_start: 9,
      result_lines: 2,
      removed: 1,
      added: 1,
      edit_coverage: 'full',
      retrieval_coverage: 'partial',
      insert_only: false,
    },
  ],
}
function mount(
  reply: () => Response | Promise<Response> = () => Response.json(evidence),
  initial = task,
  developer = false,
  references?: () => Response | Promise<Response>,
) {
  const user = userEvent.setup()
  const calls: { url: string; opts: RequestInit }[] = []
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    if (url.endsWith('/threads')) return Response.json({ threads: [], patch_sha256: sha, revision: 1 })
    calls.push({ url, opts })
    if (url.endsWith('/references') && references) return references()
    return reply()
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const api = createApi({ key: 'test-token' }, () => {})
  const openSource = vi.fn()
  const view = (current: Task, tab: string) => (
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <TaskView
          task={current}
          repo={repo}
          repos={[repo]}
          tab={tab}
          switchTab={vi.fn()}
          openSource={openSource}
          review={vi.fn()}
          inspectContext={vi.fn()}
          openTask={vi.fn()}
          act={vi.fn()}
          snapshots={{ browse: vi.fn(), task: vi.fn(), compare: vi.fn(), created: vi.fn() }}
          session={{
            actor: developer ? 'Dev' : 'QA',
            role: developer ? 'developer' : 'reviewer',
            workspace: 'Lab',
            remote_enabled: initial.mode === 'remote',
            verification_enabled: false,
            demo: initial.mode === 'demo',
            model: null,
          }}
        />
      </ApiContext.Provider>
    </QueryClientProvider>
  )
  const rendered = render(view(initial, 'diff'))
  return {
    user,
    calls,
    openSource,
    client,
    update: (current = initial, tab = 'diff') => rendered.rerender(view(current, tab)),
    open: () => user.click(screen.getByRole('button', { name: '变更依据' })),
  }
}
beforeEach(() => {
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
const region = (name: string) => within(screen.getByRole('region', { name }))
it('requests on demand only, shows bound patch, separate stages and exact source line links without affecting discussions', async () => {
  const { user, calls, openSource, open } = mount()
  await screen.findByRole('button', { name: '发起讨论 shop/x.py 新行 10' })
  expect(calls).toHaveLength(0)
  await open()
  const dialog = within(screen.getByRole('dialog', { name: '变更依据' }))
  await dialog.findByText('远程登记')
  expect(calls).toHaveLength(1)
  expect(calls[0].url).toBe('/api/tasks/change%2Bid/evidence')
  expect(calls[0].opts.method ?? 'GET').toBe('GET')
  expect(new Headers(calls[0].opts.headers).get('Authorization')).toBe('Bearer test-token')
  expect(dialog.getByText(/编辑尝试 2 次/).textContent).toContain('不含规划')
  expect(dialog.getByText(/不代表服务已收到请求/)).toBeTruthy()
  await user.click(dialog.getByText('完整摘要'))
  expect(dialog.getByText(sha).closest('details')?.open).toBe(true)
  expect(dialog.getByText(repo.revision)).toBeTruthy()
  expect(region('区块覆盖').getByText('完整覆盖')).toBeTruthy()
  expect(region('区块覆盖').getByText('部分覆盖')).toBeTruthy()
  expect(region('规划检索').queryByText('固定')).toBeNull()
  expect(region('规划检索').getByText('L10:2 – L10:4')).toBeTruthy()
  const windows = region('编辑窗口')
  expect(windows.getByText('固定')).toBeTruthy()
  expect(windows.getByText('24 字符')).toBeTruthy()
  await user.click(windows.getByText('SHA-256'))
  expect(windows.getByText(span.sha256).closest('details')?.open).toBe(true)
  await user.click(windows.getByRole('button', { name: '查看原文 shop/x.py L7:2 – L11:4' }))
  expect(openSource).toHaveBeenCalledWith({ path, start: 7, end: 11 })
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.getByRole('button', { name: '评审讨论' })).toBeTruthy()
})
it('labels replays without egress and handles empty files, insert-only changes and new paths', async () => {
  const replay: ChangeEvidence = {
    ...evidence,
    status: 'replay',
    mode: 'demo',
    attempts: 1,
    retrieval: [],
    windows: [{ ...span, start: 0, end: 0, start_column: 0, end_column: 0, characters: 0 }],
    hunks: [
      {
        ...evidence.hunks[0],
        path: 'new.py',
        base_start: 0,
        base_lines: 0,
        removed: 0,
        insert_only: true,
        edit_coverage: 'none',
      },
    ],
  }
  const { open } = mount(() => Response.json(replay), { ...task, mode: 'demo' }, true)
  await open()
  await screen.findByText(/内置回放，未外发/)
  expect(within(screen.getByRole('dialog')).getByRole('status').textContent).toBe('示例回放')
  expect(region('编辑窗口').getByText('空文件')).toBeTruthy()
  expect(region('规划检索').getByText('暂无规划检索记录。')).toBeTruthy()
  const coverage = region('区块覆盖')
  expect(coverage.getByText('纯插入')).toBeTruthy()
  expect(coverage.getByText('未覆盖')).toBeTruthy()
  expect(coverage.getByText('无基线原文')).toBeTruthy()
  expect(coverage.queryByRole('button')).toBeNull()
})
it('does not infer coverage from missing history or display an invented zero count', async () => {
  const { open } = mount(() =>
    Response.json({
      ...evidence,
      status: 'unavailable',
      attempts: 0,
      hunks: [],
      retrieval: [],
      windows: [],
      reason: '<img src=x>旧记录',
    }),
  )
  await open()
  const dialog = within(screen.getByRole('dialog'))
  await dialog.findByText('记录缺失')
  expect(dialog.getByText('<img src=x>旧记录')).toBeTruthy()
  expect(document.querySelector('dialog img')).toBeNull()
  expect(dialog.queryByRole('region')).toBeNull()
  expect(dialog.queryByRole('button', { name: '核对需求引用' })).toBeNull()
  expect(dialog.queryByText(/0 次/)).toBeNull()
  expect(dialog.getByText(sha)).toBeTruthy()
})
it.each([
  { task_id: 'stale' },
  { revision: 'other' },
  { patch_sha256: 'd'.repeat(64) },
  { mode: 'demo' },
  { status: 'replay' },
  { windows: [{ ...span, end: 4 }] },
  { hunks: [{ ...evidence.hunks[0], edit_coverage: 'trusted' }] },
])('rejects stale or malformed evidence: %j', async (change) => {
  const { open } = mount(() => Response.json({ ...evidence, ...change }))
  await screen.findByRole('button', { name: '发起讨论 shop/x.py 新行 10' })
  await open()
  expect((await screen.findByRole('alert')).textContent).toContain('不符')
  expect(screen.queryByRole('region', { name: '区块覆盖' })).toBeNull()
})
it('rechecks a late discussion digest without additional evidence requests', async () => {
  const { open, calls, client } = mount()
  await open()
  await screen.findByText('远程登记')
  client.setQueryData(['threads', task.id], { threads: [], patch_sha256: 'e'.repeat(64), revision: 2 })
  expect((await screen.findByRole('alert')).textContent).toContain('不符')
  expect(screen.queryByRole('region', { name: '编辑窗口' })).toBeNull()
  expect(calls).toHaveLength(1)
})
it('allows a retry after a server error and links a full base hunk', async () => {
  let reads = 0
  const { user, open, openSource } = mount(() =>
    ++reads === 1 ? Response.json({ detail: '暂不可用' }, { status: 503 }) : Response.json(evidence),
  )
  await screen.findByRole('button', { name: '发起讨论 shop/x.py 新行 10' })
  await open()
  await screen.findByText('暂不可用')
  await user.click(screen.getByRole('button', { name: '重试' }))
  await screen.findByText('远程登记')
  await user.click(region('区块覆盖').getByRole('button', { name: /^查看原文 / }))
  expect(openSource).toHaveBeenCalledWith({ path, start: 9, end: 10 })
  expect(reads).toBe(2)
})
it('aborts obsolete work on task change; stale completion cannot replace the new report', async () => {
  let finish!: (response: Response) => void
  const old = new Promise<Response>((resolve) => {
    finish = resolve
  })
  let reads = 0
  const { calls, open, update } = mount(() =>
    ++reads === 1 ? old : Response.json({ ...evidence, task_id: 'next', attempts: 3 }),
  )
  await screen.findByRole('button', { name: '发起讨论 shop/x.py 新行 10' })
  await open()
  update({ ...task, id: 'next' })
  expect(calls[0].opts.signal?.aborted).toBe(true)
  expect(screen.queryByRole('dialog')).toBeNull()
  await screen.findByRole('button', { name: '发起讨论 shop/x.py 新行 10' })
  await open()
  await screen.findByText(/编辑尝试 3 次/)
  await act(async () => finish(Response.json(evidence)))
  expect(screen.queryByText(/编辑尝试 2 次/)).toBeNull()
  expect(screen.getByText(/编辑尝试 3 次/)).toBeTruthy()
})

const requested = { ...task, prompt: '核对 shop/x.py 的 Store.price 以及 missing_id' }
const mention: ReferenceCandidate = {
  path,
  start: 9,
  end: 12,
  symbol: 'Store.price',
  coverage: ['partial', 'full', 'none'],
  pinned: true,
  hunks: [1],
}
const audit: TaskReferences = {
  task_id: requested.id,
  mode: 'remote',
  revision: evidence.revision,
  patch_sha256: sha,
  status: 'recorded',
  reason: null,
  omitted: 4,
  stages: [
    { stage: 'planning', seq: 3 },
    { stage: 'edit', seq: 5 },
    { stage: 'repair', seq: 8 },
  ],
  items: [
    { mention: 'Store.price', kind: 'symbol', state: 'unique', total: 1, candidates: [mention] },
    {
      mention: path,
      kind: 'path',
      state: 'ambiguous',
      total: 7,
      candidates: [1, 2, 3, 4, 5].map((n) => ({
        ...mention,
        start: n,
        end: n + 2,
        symbol: null,
        hunks: [],
      })),
    },
    { mention: 'missing_id', kind: 'symbol', state: 'missing', total: 0, candidates: [] },
  ],
}
const inspect = '核对需求引用'
const checkRegion = () => screen.findByRole('region', { name: '需求核对' })
function withReport(
  response: () => Response | Promise<Response> = () => Response.json(audit),
  e = evidence,
  t = requested,
) {
  const app = mount(() => Response.json(e), t, false, response)
  const click = async () => {
    await app.open()
    await app.user.click(await screen.findByRole('button', { name: inspect }))
  }
  return { ...app, click }
}
it('fetches references only after a click, links real hunks and navigates to exactly the indicated baseline lines', async () => {
  const { open, user, calls, openSource } = withReport()
  await open()
  const control = await screen.findByRole('button', { name: inspect })
  expect(calls.map((c) => c.url)).toEqual(['/api/tasks/change%2Bid/evidence'])
  expect(screen.queryByRole('region', { name: '需求核对' })).toBeNull()
  await user.click(control)
  const auditPanel = within(await checkRegion())
  expect(calls).toHaveLength(2)
  expect(calls[1].url).toBe('/api/tasks/change%2Bid/references')
  expect(calls[1].opts.method ?? 'GET').toBe('GET')
  expect(new Headers(calls[1].opts.headers).get('Authorization')).toBe('Bearer test-token')
  expect(auditPanel.getByText(/另有 4 项未展示/)).toBeTruthy()
  expect(auditPanel.getByText(/登记不等于送达/).textContent).toContain('不代表需求已完成')
  expect(auditPanel.getByText('允许范围内未找到')).toBeTruthy()
  expect(auditPanel.getByText('存在歧义')).toBeTruthy()
  expect(auditPanel.getByText(/匹配 7 处/).textContent).toContain('仅展示前 5 处')
  expect(auditPanel.getAllByText('未涉及变更')).toHaveLength(5)
  const item = within(auditPanel.getByRole('article', { name: '点名 Store.price' }))
  for (const text of [
    '唯一匹配',
    '固定',
    '规划 #3',
    '编辑 #5',
    '修正 #8',
    '完整覆盖',
    '部分覆盖',
    '未覆盖',
    '涉及区块',
  ])
    expect(item.getByText(text)).toBeTruthy()
  await user.click(item.getByRole('button', { name: '定位区块 shop/x.py #1' }))
  expect(document.activeElement?.classList.contains('ev-hunk')).toBe(true)
  expect(document.activeElement?.textContent).toContain('区块 1')
  await user.click(item.getByRole('button', { name: '查看原文 shop/x.py L9–12' }))
  expect(openSource).toHaveBeenCalledWith({ path, start: 9, end: 12 })
  expect(screen.queryByRole('dialog')).toBeNull()
})
it('accepts two replay stages sharing one event and avoids implying remote delivery', async () => {
  const replay: TaskReferences = {
    ...audit,
    mode: 'demo',
    status: 'replay',
    omitted: 0,
    stages: [
      { stage: 'planning', seq: 4 },
      { stage: 'edit', seq: 4 },
    ],
    items: [
      { ...audit.items[0], candidates: [{ ...mention, pinned: false, coverage: ['full', 'partial'] }] },
    ],
  }
  const { click } = withReport(
    () => Response.json(replay),
    { ...evidence, mode: 'demo', status: 'replay', attempts: 1 },
    { ...requested, mode: 'demo' },
  )
  await click()
  const panel = within(await checkRegion())
  expect(panel.getByText('规划 #4')).toBeTruthy()
  expect(panel.getByText('编辑 #4')).toBeTruthy()
  expect(panel.getByText(/示例回放未外发/)).toBeTruthy()
  expect(panel.queryByText(/修正 #/)).toBeNull()
})
it('opens empty-file references without a synthetic L0 anchor', async () => {
  const { click, user, openSource } = withReport(() =>
    Response.json({
      ...audit,
      items: [
        {
          ...audit.items[1],
          state: 'unique',
          total: 1,
          candidates: [{ ...mention, start: 0, end: 0, symbol: null, hunks: [] }],
        },
      ],
    }),
  )
  await click()
  const panel = within(await checkRegion())
  await user.click(panel.getByRole('button', { name: '查看原文 shop/x.py 空文件' }))
  expect(openSource).toHaveBeenCalledWith({ path, start: 0, end: 0 })
  const target = openSource.mock.calls[0][0]
  const source = render(<Source content="" start={target.start} end={target.end} />)
  expect(source.container.textContent).toContain('空文件')
  expect(source.container.querySelector('.highlighted')).toBeNull()
  expect(source.container.textContent).not.toContain('L0')
})
it('distinguishes no mentions from insufficient history, without requests while collapsed', async () => {
  let checks = 0
  const { user, click } = withReport(() =>
    Response.json({
      ...audit,
      items: [],
      omitted: 0,
      ...(++checks === 2 && {
        status: 'unavailable',
        stages: [],
        reason: '<img src=x>历史记录缺失',
      }),
    }),
  )
  await click()
  await screen.findByText(/未识别到明确点名/)
  await user.click(screen.getByRole('button', { name: '收起需求核对' }))
  expect(screen.queryByRole('region', { name: '需求核对' })).toBeNull()
  expect(checks).toBe(1)
  await user.click(screen.getByRole('button', { name: inspect }))
  const unavailable = await screen.findByText(/缺少引用记录/)
  expect(unavailable.textContent).toContain('<img src=x>历史记录缺失')
  expect(unavailable.querySelector('img')).toBeNull()
  expect(checks).toBe(2)
})
it.each([
  { task_id: 'other' },
  { revision: 'stale' },
  { mode: 'demo' },
  { status: 'replay' },
  { patch_sha256: 'f'.repeat(64) },
  { stages: [audit.stages[0], audit.stages[1], { stage: 'repair', seq: 5 }] },
  { stages: [audit.stages[0], audit.stages[1]], items: [] },
  { items: Array(17).fill(audit.items[0]) },
  { items: [{ ...audit.items[0], mention: 'not requested' }] },
  { items: [{ ...audit.items[1], candidates: Array(6).fill(mention) }] },
  ...[
    { path: 'other/file.py' },
    { coverage: ['full', 'partial'] },
    { coverage: ['full', 'partial', 'invented'] },
    { hunks: [2] },
  ].map((change) => ({
    items: [{ ...audit.items[0], candidates: [{ ...mention, ...change }] }],
  })),
])(
  'rejects mismatched references case %# without losing the verified change evidence',
  async (changes) => {
    const { click } = withReport(() => Response.json({ ...audit, ...changes }))
    await click()
    expect((await screen.findByRole('alert')).textContent).toContain('需求引用与当前任务')
    expect(screen.queryByRole('region', { name: '需求核对' })).toBeNull()
    expect(region('区块覆盖').getByText('完整覆盖')).toBeTruthy()
  },
)
it('retries only the failing reference request and does not expose its raw error body', async () => {
  let reads = 0
  const { click, user, calls } = withReport(() =>
    ++reads === 1
      ? Response.json({ detail: 'private diagnostic' }, { status: 503 })
      : Response.json(audit),
  )
  await click()
  await screen.findByText(/读取需求引用失败/)
  expect(screen.queryByText('private diagnostic')).toBeNull()
  await user.click(screen.getByRole('button', { name: '重试' }))
  await checkRegion()
  expect(calls.filter((c) => c.url.endsWith('/references'))).toHaveLength(2)
  expect(calls.filter((c) => c.url.endsWith('/evidence'))).toHaveLength(1)
})
it('cancels an outstanding reference request after the patch binding changes', async () => {
  let finish!: (r: Response) => void
  const pending = new Promise<Response>((done) => {
    finish = done
  })
  const { click, client, calls } = withReport(() => pending)
  await click()
  const signal = calls.find((c) => c.url.endsWith('/references'))?.opts.signal
  expect(signal?.aborted).toBe(false)
  client.setQueryData(['threads', task.id], { threads: [], patch_sha256: 'e'.repeat(64), revision: 2 })
  await screen.findByRole('alert')
  expect(signal?.aborted).toBe(true)
  await act(async () => {
    finish(Response.json(audit))
    await pending
  })
  expect(screen.queryByRole('region', { name: '需求核对' })).toBeNull()
  expect(screen.queryByRole('button', { name: inspect })).toBeNull()
})

it('is scoped to diff content, including the plain diff fallback', async () => {
  const { calls, update } = mount(undefined, { ...task, diff: '' })
  const action = () => screen.queryByRole('button', { name: '变更依据' })
  expect(action()).toBeNull()
  update(task, 'plan')
  expect(action()).toBeNull()
  update({ ...task, status: 'failed', diff: 'plain diff' })
  expect(action()).toBeTruthy()
  expect(calls).toHaveLength(0)
})
