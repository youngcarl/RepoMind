import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  ApiContext,
  createApi,
  type Task,
  type Repo,
  type TransplantInput,
  type TransplantResult,
} from './api'
import { TransplantDialog } from './Transplant'

function repo(id: string): Repo {
  return {
    id,
    name: 'shop-' + id,
    sample: false,
    revision: id.repeat(64),
    created_at: '2026-01-01',
    files: [],
    symbols: 0,
    edges: [],
  }
}
const base = repo('a'),
  target = repo('b'),
  other = repo('c'),
  all = [base, target, other]
const patch = 'd'.repeat(64)
const task: Task = {
  id: 'parent+id',
  repo_id: base.id,
  requested_by: 'Author',
  status: 'approved',
  prompt: '修改价格',
  mode: 'remote',
  created_at: '2026-01-01',
  updated_at: '2026-01-02',
  summary: '',
  plan: [],
  refs: [],
  checks: [],
  diff: 'approved change',
  error: null,
  model: 'fixture',
  review: {
    decision: 'approve',
    actor: 'Reviewer',
    comment: '核对完成',
    at: '2026-01-02',
    base_revision: base.revision,
    patch_sha256: patch,
  },
  usage: { calls: 2, input_tokens: 123, output_tokens: 456 },
}
const binding: TransplantInput = {
  target_id: target.id,
  target_revision: target.revision,
  base_revision: base.revision,
  patch_sha256: patch,
}
const trial: TransplantResult = {
  ...binding,
  status: 'ready',
  result_revision: 'e'.repeat(64),
  reason: null,
  checks: [{ name: 'Python 语法', detail: '仅静态检查', status: 'passed' }],
  files: [
    {
      path: 'shop/price.py',
      status: 'relocated',
      hunks: [
        { base_line: 4, target_line: 8, status: 'relocated', before_lines: 1, after_lines: 1 },
        { base_line: 11, target_line: 11, status: 'exact', before_lines: 1, after_lines: 2 },
      ],
    },
  ],
  diff: '--- a/shop/price.py\n+++ b/shop/price.py\n@@ -8 +8 @@\n-previous\n+<img src=x onerror=oops()>\n',
}
type Reply = (body: TransplantInput) => Response | Promise<Response>
function mount(reply: Reply = () => Response.json(trial), initial = task, options = all) {
  const user = userEvent.setup()
  const calls: { url: string; opts: RequestInit; body: TransplantInput }[] = []
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    const body = JSON.parse(String(opts.body))
    calls.push({ url, opts, body })
    return reply(body)
  })
  const client = new QueryClient()
  const api = createApi({ key: 'fixture-token' }, () => {})
  const view = (current: Task, repos: Repo[]) => (
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <TransplantDialog task={current} repo={base} repos={repos} close={() => {}} />
      </ApiContext.Provider>
    </QueryClientProvider>
  )
  const screenView = render(view(initial, options))
  const select = screen.getByRole('combobox', { name: '目标快照' })
  const action = () => screen.getByRole('button', { name: '开始试算' })
  return {
    user,
    select,
    action,
    calls,
    update: (current = task, repos = all) => screenView.rerender(view(current, repos)),
    run: async () => {
      await user.selectOptions(select, target.id)
      await user.click(action())
    },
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

it('requires explicit selection and submission, authenticates and renders a new, inert preview only', async () => {
  const { user, select, action, calls } = mount()
  expect(action().hasAttribute('disabled')).toBe(true)
  expect(screen.getAllByRole('option')).toHaveLength(3)
  expect(screen.queryByRole('option', { name: /shop-a/ })).toBeNull()
  await user.selectOptions(select, target.id)
  expect(calls).toHaveLength(0)
  await user.click(action())
  const panel = within(await screen.findByRole('region', { name: '试应用结果' }))
  expect(panel.getByRole('status').textContent).toBe('可试应用')
  expect(calls).toHaveLength(1)
  expect(calls[0].url).toBe('/api/tasks/parent%2Bid/transplant/preview')
  expect(calls[0].opts.method).toBe('POST')
  expect(new Headers(calls[0].opts.headers).get('authorization')).toBe('Bearer fixture-token')
  expect(calls[0].body).toEqual(binding)
  expect(panel.getByText(trial.result_revision!)).toBeTruthy()
  expect(panel.getByText('已重新定位')).toBeTruthy()
  expect(panel.getByText('原位匹配')).toBeTruthy()
  expect(panel.getByRole('region', { name: '区块定位' }).textContent).toContain('目标 L8')
  expect(panel.getByRole('region', { name: '静态检查' }).textContent).toContain('Python 语法')
  const diff = panel.getByRole('region', { name: '预览差异' })
  expect(diff.querySelector('.row.add code')?.textContent).toBe('<img src=x onerror=oops()>')
  expect(diff.querySelector('img')).toBeNull()
  expect(screen.queryByRole('button', { name: /下载|生成|提交|批准/ })).toBeNull()
})
it.each([
  ['already_applied', '已应用'],
  ['conflict', '存在冲突'],
  ['blocked', '未通过检查'],
] as const)('explains %s without a proposed version or diff', async (status, label) => {
  const { run } = mount(() =>
    Response.json({
      ...trial,
      status,
      reason: '服务端判定',
      result_revision: null,
      diff: '',
      files: [
        {
          path: 'x.py',
          status: 'conflict',
          hunks: ['missing', 'ambiguous', 'overlap', 'changed'].map((kind, i) => ({
            status: kind,
            base_line: i + 1,
            target_line: null,
            before_lines: 1,
            after_lines: 2,
          })),
        },
      ],
    }),
  )
  await run()
  expect((await screen.findByRole('status')).textContent).toBe(label)
  expect(screen.queryByRole('region', { name: '预览差异' })).toBeNull()
  expect(screen.getByText('服务端判定')).toBeTruthy()
  for (const message of ['未找到原文', '多处匹配', '区块重叠', '原文已变更'])
    expect(screen.getByText(message)).toBeTruthy()
})
it('rejects a response bound to a different revision and permits an explicit retry', async () => {
  let n = 0
  const { run, action, user, calls } = mount(() =>
    Response.json(++n === 1 ? { ...trial, target_revision: 'stale' } : trial),
  )
  await run()
  await screen.findByText(/试算结果与当前快照/)
  expect(screen.queryByRole('region', { name: '预览差异' })).toBeNull()
  await user.click(action())
  await screen.findByRole('region', { name: '预览差异' })
  expect(calls).toHaveLength(2)
})
it('drops a slow response after switching targets and aborts even if transport ignores the abort signal', async () => {
  let release!: (r: Response) => void
  const pending = new Promise<Response>((resolve) => {
    release = resolve
  })
  const { user, run, action, select, calls } = mount((body) =>
    body.target_id === target.id
      ? pending
      : Response.json({ ...trial, ...body, result_revision: 'new-target' }),
  )
  await run()
  await user.selectOptions(select, other.id)
  expect(calls[0].opts.signal?.aborted).toBe(true)
  await user.click(action())
  await screen.findByText('new-target')
  await act(async () => {
    release(Response.json(trial))
    await pending
  })
  expect(screen.queryByText(trial.result_revision!)).toBeNull()
  expect(screen.getByText('new-target')).toBeTruthy()
})
it('clears computed output when a target or approval changes, never recalculating automatically', async () => {
  const { run, update, calls } = mount()
  await run()
  await screen.findByRole('region', { name: '预览差异' })
  update(task, [base, { ...target, revision: 'new' }])
  expect(screen.queryByRole('region', { name: '试应用结果' })).toBeNull()
  update({ ...task, review: null })
  expect(screen.getByRole('button', { name: '开始试算' }).hasAttribute('disabled')).toBe(true)
  expect(calls).toHaveLength(1)
})
it('does not suggest self-application or accept a mismatched approved base', () => {
  const { update, calls, select } = mount(undefined, task, [base])
  expect(select.hasAttribute('disabled')).toBe(true)
  expect(screen.getByText(/暂无其他快照/)).toBeTruthy()
  update({ ...task, review: { ...task.review!, base_revision: 'mismatch' } })
  expect(screen.getByText(/基线版本不匹配/)).toBeTruthy()
  expect(calls).toHaveLength(0)
})
it('retains server conflict feedback without retrying on its own', async () => {
  const { run, calls } = mount(() => Response.json({ detail: '目标已变化' }, { status: 409 }))
  await run()
  expect((await screen.findByRole('alert')).textContent).toContain('目标已变化')
  expect(calls).toHaveLength(1)
})
