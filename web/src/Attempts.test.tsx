import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiContext, createApi, type AttemptReceipt, type Repo, type Task, type TaskEvent } from './api'
import { AttemptButton, matchesAttempts } from './Attempts'

const path = 'app/订单.py'
const repo: Repo = {
  id: 'repo',
  name: 'Shop',
  revision: 'a'.repeat(64),
  created_at: '2026-01-01',
  sample: false,
  files: [
    { path, language: 'Python', lines: 60 },
    { path: 'blank.py', language: 'Python', lines: 0 },
  ],
  symbols: 3,
  edges: [],
}
const task: Task = {
  id: 'error+1',
  repo_id: repo.id,
  status: 'failed',
  mode: 'remote',
  context_digest: 'b'.repeat(64),
  prompt: 'USER-TEXT',
  requested_by: 'author',
  created_at: '2026-01-01',
  updated_at: '2026-01-01',
  summary: '',
  checks: [],
  refs: [],
  plan: [],
  diff: '',
  error: '',
  review: null,
  model: 'fixture',
  usage: { calls: 3, input_tokens: 123, output_tokens: 15, reported_calls: 3 },
}
const span = {
  path,
  start: 6,
  end: 8,
  start_column: 3,
  end_column: 11,
  characters: 25,
  sha256: 'c'.repeat(64),
  pinned: true,
}
const empty = {
  path: 'blank.py',
  start: 0,
  end: 0,
  start_column: 0,
  end_column: 0,
  characters: 0,
  sha256: 'd'.repeat(64),
  pinned: false,
}
const data: AttemptReceipt = {
  task_id: task.id,
  repo_id: repo.id,
  revision: repo.revision,
  context_digest: task.context_digest!,
  status: 'recorded',
  attempts: [
    { stage: 'planning', seq: 3, spans: [span] },
    { stage: 'edit', seq: 7, spans: [span, empty] },
    { stage: 'repair', seq: 11, spans: [span, empty] },
  ],
}
const events: TaskEvent[] = [3, 5, 7, 11].map((seq) => ({
  seq,
  kind: seq === 5 ? 'step' : 'model',
  message: 'NOT A RECEIPT',
  paths: [],
  at: task.created_at,
}))
const button = (name: string) => screen.getByRole('button', { name })
const dialog = () => within(screen.getByRole('dialog', { name: '请求范围' }))

function mount(
  respond: () => Response | Promise<Response> = () => Response.json(data),
  initial = task,
  log = events,
) {
  const user = userEvent.setup()
  const source = vi.fn()
  const calls: { url: string; opts: RequestInit }[] = []
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    calls.push({ url, opts })
    return respond()
  })
  const client = new QueryClient()
  const api = createApi({ key: 'test-only' }, () => {})
  const view = (current: Task, trace?: TaskEvent[], waiting = false) => (
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <AttemptButton task={current} repo={repo} events={trace} waiting={waiting} openSource={source} />
      </ApiContext.Provider>
    </QueryClientProvider>
  )
  const result = render(view(initial, log))
  return {
    calls,
    user,
    source,
    open: () => user.click(button('核对请求范围')),
    update: (current = initial, trace?: TaskEvent[], waiting = false) =>
      result.rerender(view(current, trace, waiting)),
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
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('fetches one receipt only on demand and switches real model events without exposing source text', async () => {
  const { user, calls, source, open } = mount()
  expect(calls).toHaveLength(0)
  await open()
  const report = dialog()
  await report.findByText('远程登记')
  expect(calls[0].url).toBe('/api/tasks/error%2B1/attempts')
  expect(calls[0].opts.method ?? 'GET').toBe('GET')
  expect(new Headers(calls[0].opts.headers).get('Authorization')).toBe('Bearer test-only')
  expect(report.getByText(/登记不代表送达或计费/)).toBeTruthy()
  expect(report.queryByText('USER-TEXT')).toBeNull()
  expect(report.queryByText('NOT A RECEIPT')).toBeNull()
  await user.click(report.getByText('完整摘要'))
  expect(report.getByText(task.context_digest!)).toBeTruthy()
  expect(report.getByText(repo.revision)).toBeTruthy()
  expect(button('规划').getAttribute('aria-pressed')).toBe('true')
  expect(button('规划').textContent).toContain('事件 #3')
  expect(report.getByText('固定')).toBeTruthy()
  const planning = within(report.getByRole('region', { name: '规划检索' }))
  await user.click(planning.getByText('SHA-256'))
  expect(planning.getByText(span.sha256).closest('details')?.open).toBe(true)
  await user.click(button('编辑'))
  expect(button('编辑').textContent).toContain('事件 #7')
  expect(report.getByRole('region', { name: '编辑窗口' })).toBeTruthy()
  expect(report.getByText(span.sha256).closest('details')?.open).toBe(false)
  button('修正').focus()
  await user.keyboard('{Enter}')
  expect(button('修正').textContent).toContain('事件 #11')
  expect(report.getByRole('region', { name: '修正窗口' })).toBeTruthy()
  expect(calls).toHaveLength(1)
  await user.click(button('查看原文 ' + path + ' L6:3 – L8:11'))
  expect(source).toHaveBeenCalledWith({ path, start: 6, end: 8 })
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('represents empty files without fabricated positions or row zero in the label', async () => {
  const { user, open, source } = mount()
  await open()
  await user.click(await dialog().findByRole('button', { name: '编辑' }))
  expect(dialog().getByText('空文件')).toBeTruthy()
  expect(dialog().queryByText(/L0:/)).toBeNull()
  await user.click(button('查看原文 blank.py 空文件'))
  expect(source).toHaveBeenCalledWith({ path: 'blank.py', start: 0, end: 0 })
})

it.each(['none', 'unavailable'] as const)(
  'distinguishes %s from an attempt with no snippets',
  async (status) => {
    const zero = status === 'none'
    const current: Task = {
      ...task,
      context_digest: null,
      status: 'cancelled',
      usage: { ...task.usage, calls: zero ? 0 : 3 },
    }
    const { open } = mount(
      () => Response.json({ ...data, context_digest: null, status, attempts: [] }),
      current,
      zero ? [] : events,
    )
    await open()
    const modal = dialog()
    await modal.findByText(zero ? '未登记请求' : '记录缺失')
    expect(modal.queryByRole('group', { name: '请求阶段' })).toBeNull()
    expect(modal.queryByRole('alert')).toBeNull()
  },
)

it('rejects mismatch, retries with a validated record, and checks late event logs without another request', async () => {
  let tries = 0
  const { user, open, calls, update } = mount(() =>
    Response.json(tries++ ? data : { ...data, revision: 'stale' }),
  )
  await open()
  const modal = dialog()
  await modal.findByRole('alert')
  expect(modal.queryByText(path)).toBeNull()
  await user.click(button('重试'))
  await modal.findByText(path)
  update(task, events.slice(1))
  expect(modal.getByRole('alert')).toBeTruthy()
  expect(modal.queryByText(path)).toBeNull()
  expect(calls).toHaveLength(2)
})

it('only enables terminal remote tasks and aborts a late receipt on task change', async () => {
  let resolve!: (r: Response) => void
  const { calls, open, update } = mount(
    () =>
      new Promise<Response>((r) => {
        resolve = r
      }),
  )
  await open()
  update({ ...task, id: 'another' }, events)
  expect(calls[0].opts.signal?.aborted).toBe(true)
  await act(async () => resolve(Response.json(data)))
  expect(screen.queryByRole('dialog')).toBeNull()
  for (const status of [
    'running',
    'queued',
    'failed',
    'cancelled',
    'pending_review',
    'approved',
    'rejected',
  ] as const) {
    update({ ...task, status }, events)
    expect(!!screen.queryByRole('button', { name: '核对请求范围' })).toBe(
      !['running', 'queued'].includes(status),
    )
  }
  update({ ...task, mode: 'demo' }, events)
  expect(screen.queryByRole('button', { name: '核对请求范围' })).toBeNull()
  expect(calls).toHaveLength(1)
})

it('binds task, snapshot, context, count, ordered stages, model seq and valid file spans', () => {
  const args = { task, repo, events }
  expect(matchesAttempts(data, args)).toBe(true)
  expect(matchesAttempts(data, { task, repo })).toBe(true)
  const [first, edit, last] = data.attempts
  expect(matchesAttempts({ ...data, attempts: [{ ...first, spans: [] }, edit, last] }, args)).toBe(true)
  expect(
    matchesAttempts(
      { ...data, status: 'unavailable', attempts: [] },
      { repo, task: { ...task, usage: { ...task.usage, calls: 0 } } },
    ),
  ).toBe(false)
  const invalid: Partial<AttemptReceipt>[] = [
    { task_id: 'other' },
    { repo_id: 'other' },
    { revision: 'other' },
    { context_digest: null },
    { status: 'none', attempts: [] },
    { status: 'unavailable' },
    { attempts: [first, edit] },
    { attempts: [{ ...first, spans: Array(9).fill(span) }, edit, last] },
    { attempts: [first, { ...edit, spans: [{ ...span, characters: 11001 }] }, last] },
    { attempts: [edit, first, last] },
    { attempts: [{ ...first, seq: 2 }, edit, last] },
    { attempts: [first, { ...edit, stage: 'repair' }, last] },
    ...[
      { ...span, path: 'missing.py' },
      { ...span, end: 101 },
      { ...span, start_column: 0 },
      { ...span, sha256: 'bad' },
      { ...span, characters: 1 },
      { ...empty, start: 1 },
    ].map((s) => ({ attempts: [{ ...first, spans: [s] }, edit, last] })),
  ]
  for (const patch of invalid) expect(matchesAttempts({ ...data, ...patch }, args)).toBe(false)
  expect(
    matchesAttempts({ ...data, attempts: [first, { ...edit, seq: 2 }, last] }, { task, repo }),
  ).toBe(false)
})
