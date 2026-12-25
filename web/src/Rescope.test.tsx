import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiContext, createApi, type PreviewInput, type Repo, type Session, type Task } from './api'
import { Composer } from './Dialogs'
import { quotaFixture } from './quota-fixture'

const paths = ['a.py', 'b.py', 'c.py', 'd.py']
const repo: Repo = {
  id: 'sample',
  name: 'sample',
  revision: 'frozen',
  sample: true,
  created_at: '',
  edges: [],
  symbols: 2,
  files: paths.map((path) => ({ path, lines: 3, language: 'Python' })),
}
const session: Session = {
  workspace: 'team',
  actor: 'alex',
  role: 'developer',
  demo: false,
  remote_enabled: true,
  model: 'fixture',
  verification_enabled: false,
}
const parent: Task = {
  id: 'old',
  repo_id: repo.id,
  prompt: '核对订单金额边界',
  requested_by: session.actor,
  created_at: '',
  updated_at: '',
  status: 'failed',
  mode: 'remote',
  context_digest: 'before',
  summary: '',
  checks: [],
  diff: '',
  refs: [],
  plan: [],
  review: null,
  error: null,
  usage: { calls: 1, input_tokens: 0, output_tokens: 0 },
  model: 'fixture',
}
const next: Task = { ...parent, id: 'different', status: 'queued', context_digest: 'after' }
const draft = { parent, excluded: ['d.py', 'c.py'], pinned: ['b.py', 'a.py'] }
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement
const consent = () =>
  screen.findByRole('checkbox', { name: '同意远程外发' }) as Promise<HTMLInputElement>
const preview = '预览外发内容',
  submit = '提交远程任务'
function setup(
  create: () => Response | Promise<Response> = () => Response.json(next),
  digest = 'after',
) {
  const calls: { path: string; input: PreviewInput; key: string | null }[] = []
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/quota') return Response.json(quotaFixture)
    const input = JSON.parse(String(init.body)) as PreviewInput
    calls.push({ path, input, key: new Headers(init.headers).get('Idempotency-Key') })
    if (path === '/api/tasks') return create()
    if (path !== '/api/context/preview') throw Error(path)
    const pins = input.pinned_paths ?? []
    return Response.json({
      ...input,
      digest,
      revision: repo.revision,
      model: 'fixture',
      provider: 'test',
      file_count: paths.length,
      inventory: paths.filter((p) => !input.excluded_paths.includes(p)),
      candidate_tests: [],
      import_edges: [],
      limits: { files: 6, characters: 26000, per_file: 11000 },
      evidence: pins.map((path) => ({ path, start: 1, end: 1, symbol: 'quote', snippet: 'quote()' })),
      ...(pins.length && {
        pinned_windows: pins.map((path) => ({
          path,
          start: 1,
          end: 1,
          text: 'quote()',
          truncated: false,
        })),
      }),
    })
  })
  const client = new QueryClient()
  const api = createApi({ key: 'synthetic' }, () => {})
  const done = vi.fn()
  const user = userEvent.setup()
  function mount() {
    return render(
      <QueryClientProvider client={client}>
        <ApiContext.Provider value={api}>
          <Composer rescope={draft} repo={repo} session={session} close={() => {}} done={done} />
        </ApiContext.Provider>
      </QueryClientProvider>,
    )
  }
  const view = mount()
  async function authorize() {
    await user.click(button('取消固定 a.py'))
    await user.click(button(preview))
    await user.click(await consent())
  }
  return { calls, user, done, view, mount, authorize }
}
beforeEach(() => {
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
})

it('rejects a stale response even when the exclusions and pins have not changed', async () => {
  const { calls, user } = setup(undefined, 'before')
  await user.type(screen.getByRole('textbox', { name: '任务描述' }), '，仅检查整数')
  await user.click(button(preview))
  await screen.findByText(/预览仍指向原任务/)
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button(submit).disabled).toBe(true)
  expect(calls.map((x) => x.path)).toEqual(['/api/context/preview'])
})

it('requires a substantive edit and restores neither consent nor a preview after reverting a set', async () => {
  const { calls, user, authorize } = setup()
  expect(screen.getByRole('dialog', { name: '调整范围新建' })).toBeTruthy()
  expect(screen.getByText(/独立创建远程任务/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: '示例回放' })).toBeNull()
  const text = screen.getByRole('textbox', { name: '任务描述' }) as HTMLTextAreaElement
  expect(text.value).toBe(parent.prompt)
  await user.type(text, '  ')
  expect(button(preview).disabled).toBe(true)
  await user.click(button('调整外发范围'))
  const excluded = screen.getByRole('checkbox', { name: '排除文件 d.py' }) as HTMLInputElement
  expect(excluded.checked).toBe(true)
  await user.click(excluded)
  expect(button(preview).disabled).toBe(false)
  await user.click(excluded)
  expect(button(preview).disabled).toBe(true)
  expect(calls).toHaveLength(0)
  await authorize()
  expect(button(submit).disabled).toBe(false)
  await user.click(button('固定文件 a.py'))
  expect(button(preview).disabled).toBe(true)
  expect(button(submit).disabled).toBe(true)
  await user.type(text, '新增验证')
  await user.click(button(preview))
  expect((await consent()).checked).toBe(false)
  expect(calls.map((c) => c.path)).toEqual(['/api/context/preview', '/api/context/preview'])
})

it('uses a fresh, independent task with the same request key after an uncertain response and reopen', async () => {
  let attempt = 0
  const { calls, user, authorize, view, mount, done } = setup(() =>
    ++attempt === 1 ? Response.json({ detail: 'unknown' }, { status: 503 }) : Response.json(next),
  )
  await authorize()
  await user.click(button(submit))
  await screen.findByText(/提交结果未确认/)
  expect(done).not.toHaveBeenCalled()
  view.unmount()
  mount()
  await authorize()
  await user.click(button(submit))
  await waitFor(() => expect(done).toHaveBeenCalledOnce())
  expect(done.mock.calls[0][0]).toEqual(next)
  const posts = calls.filter((c) => c.path === '/api/tasks')
  expect(posts).toHaveLength(2)
  expect(posts[0].key).toBeTruthy()
  expect(posts[0].key).toBe(posts[1].key)
  expect(posts[1].input).toEqual({
    repo_id: repo.id,
    prompt: parent.prompt,
    excluded_paths: draft.excluded,
    pinned_paths: ['b.py'],
    context_digest: 'after',
    mode: 'remote',
    confirm_remote: true,
  })
})

it('rejects old, linked, cross-author, mismatched digest and wrong snapshot results', async () => {
  const changes = [
    { id: parent.id },
    { retry_of: parent.id },
    { revision_of: parent.id },
    { requested_by: 'someone' },
    { context_digest: 'before' },
    { repo_id: 'other' },
    { mode: 'demo' },
    { prompt: 'changed' },
  ]
  let i = 0
  const { done, user, authorize, calls } = setup(() => Response.json({ ...next, ...changes[i++] }))
  await authorize()
  for (const _change of changes) {
    await user.click(button(submit))
    await screen.findByText(/创建结果与新任务不匹配/)
  }
  expect(i).toBe(changes.length)
  expect(done).not.toHaveBeenCalled()
  expect(new Set(calls.slice(1).map((c) => c.key)).size).toBe(1)
})

it('does not redirect when an in-flight request completes after navigation', async () => {
  let resolve!: (value: Response) => void
  const pending = new Promise<Response>((r) => {
    resolve = r
  })
  const { done, user, authorize, view, calls } = setup(() => pending)
  await authorize()
  await user.click(button(submit))
  expect(calls.at(-1)?.path).toBe('/api/tasks')
  view.unmount()
  await act(async () => {
    resolve(Response.json(next))
    await pending
  })
  expect(done).not.toHaveBeenCalled()
})
