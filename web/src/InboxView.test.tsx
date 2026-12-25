import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import type { InboxItem, InboxPage, Repo, Task, Thread } from './api'

const at = '2026-02-01T00:00:00Z'
const recent: Repo = {
  id: 'latest+repo',
  name: 'Shop',
  files: [],
  revision: 'current',
  created_at: at,
  sample: true,
  edges: [],
  symbols: 0,
}
const archive: Repo = { ...recent, id: 'archive', name: 'Archive', revision: 'old' }
const pinned: Task = {
  id: 'outside',
  repo_id: archive.id,
  prompt: '归档任务的详细内容',
  mode: 'demo',
  requested_by: 'Dev',
  status: 'pending_review',
  created_at: at,
  updated_at: at,
  model: null,
  review: null,
  error: null,
  usage: { calls: 0, input_tokens: 0, output_tokens: 0 },
  plan: [],
  summary: '',
  checks: [],
  refs: [],
  diff: '--- a/shop/price.py\n+++ b/shop/price.py\n@@ -2 +2 @@\n-before\n+after\n',
}
const target: Thread = {
  id: 'discuss+2',
  path: 'shop/price.py',
  side: 'new',
  line: 2,
  messages: [{ actor: 'QA', role: 'reviewer', body: '请说明边界', at }],
  resolved_at: null,
  resolved_by: null,
}
const other: Thread = { ...target, id: 'earlier', side: 'old', resolved_at: at, resolved_by: 'QA' }
const entry: InboxItem = {
  task_id: pinned.id,
  repo_id: archive.id,
  repo_name: archive.name,
  requested_by: 'Dev',
  created_at: at,
  updated_at: at,
  kind: 'reply',
  reply_count: 1,
  resolve_count: 0,
  mode: 'demo',
  thread_id: target.id,
}
const counts = { review: 0, resolve: 0, reply: 1, revise: 0 }
const standard: InboxPage = { items: [entry], counts, next_cursor: null }
const empty: InboxPage = { items: [], counts: { ...counts, reply: 0 }, next_cursor: null }
const cursor = 'other + / = & ? % 记录'
type Config = {
  start?: string
  reviewer?: boolean
  noRepos?: boolean
  inbox?: (args: URLSearchParams, index: number, reviewer: boolean) => Response | Promise<Response>
}
function mount({
  start = 'page=inbox&repo=latest%2Brepo',
  reviewer = false,
  noRepos = false,
  inbox,
}: Config = {}) {
  const requests: {
    url: string
    params: URLSearchParams
    headers: Headers
    signal?: AbortSignal | null
  }[] = []
  const reads = () => requests.filter((r) => r.url.startsWith('/api/inbox?'))
  const user = userEvent.setup()
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    const headers = new Headers(opts.headers)
    const params = new URL(url, 'http://localhost').searchParams
    const reviewing = reviewer || headers.get('X-Demo-Role') === 'reviewer'
    requests.push({ url, params, headers, signal: opts.signal })
    if (url === '/api/session')
      return Response.json({
        actor: reviewing ? 'QA' : 'Dev',
        role: reviewing ? 'reviewer' : 'developer',
        workspace: 'Lab',
        demo: true,
        remote_enabled: false,
        model: null,
        verification_enabled: false,
      })
    if (url === '/api/repos') return Response.json(noRepos ? [] : [recent])
    if (url === '/api/tasks') return Response.json([])
    if (url === '/api/repos/archive') return Response.json(archive)
    if (url === '/api/tasks/outside') return Response.json(pinned)
    if (url === '/api/tasks/outside/threads')
      return Response.json({
        threads: [
          other,
          reviewing
            ? {
                ...target,
                messages: [...target.messages, { actor: 'Dev', role: 'developer', body: '已解决', at }],
              }
            : target,
        ],
        patch_sha256: 'sha',
        revision: 1,
      })
    if (url.startsWith('/api/inbox?'))
      return inbox ? inbox(params, reads().length, reviewing) : Response.json(standard)
    throw new Error(url)
  })
  window.history.replaceState(null, '', '/#' + start)
  render(<App />)
  return { user, reads, requests }
}
const btn = (name: string) => screen.getByRole('button', { name })
const ready = (name: string) => screen.findByRole('button', { name })
const rows = () => within(screen.getByRole('region', { name: '待办任务' }))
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
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it.each([false, true])(
  'only fetches the queue on entry, resolves historic IDs not in either list, then focuses the exact discussion. reviewer=%s',
  async (reviewer) => {
    const { user, reads, requests } = mount({
      reviewer,
      start: 'page=tasks&repo=latest%2Brepo',
      inbox: () =>
        Response.json(
          reviewer
            ? {
                ...standard,
                counts: { ...empty.counts, resolve: 1 },
                items: [{ ...entry, kind: 'resolve', reply_count: 0, resolve_count: 1 }],
              }
            : standard,
        ),
    })
    await ready('评审收件箱')
    expect(reads()).toHaveLength(0)
    await user.click(btn('评审收件箱'))
    await ready('打开任务 outside')
    expect(reads()).toHaveLength(1)
    expect(Object.fromEntries(reads()[0].params)).toEqual({ kind: 'all', limit: '10' })
    expect(requests.some((r) => r.url.includes('/tasks/outside'))).toBe(false)
    expect(screen.queryByText(pinned.prompt)).toBeNull()
    expect(rows().getByText(archive.name)).toBeTruthy()
    expect(btn(reviewer ? '待解决' : '待回复').textContent).toContain('1')
    await user.click(btn('打开任务 outside'))
    await ready(reviewer ? '解决讨论' : '回复讨论')
    await waitFor(() => expect(document.activeElement?.id).toBe('thread-' + target.id))
    const params = new URLSearchParams(location.hash.slice(1))
    expect(params.get('thread')).toBe(target.id)
    expect(params.get('task')).toBe(pinned.id)
    expect(params.get('repo')).toBe(archive.id)
    expect(requests.filter((r) => r.url === '/api/repos/archive')).toHaveLength(1)
    expect(requests.filter((r) => r.url === '/api/tasks/outside')).toHaveLength(1)
    expect(document.activeElement?.closest('details')?.open).toBe(true)
    await user.click(btn('刷新讨论'))
    await waitFor(() => expect(requests.filter((r) => r.url.endsWith('/threads'))).toHaveLength(2))
    expect(document.activeElement).toBe(btn('刷新讨论'))
  },
)
it('starts directly on an old snapshot with no broad task fetch until actually opening the task', async () => {
  const { user, requests, reads } = mount({
    start: 'page=inbox&repo=archive&scope=repository',
    noRepos: true,
  })
  await ready('打开任务 outside')
  expect(requests.filter((r) => r.url === '/api/repos/archive')).toHaveLength(1)
  expect(requests.filter((r) => r.url.startsWith('/api/tasks'))).toHaveLength(0)
  expect(reads()[0].params.get('repo_id')).toBe('archive')
  await user.click(btn('刷新收件箱'))
  await ready('打开任务 outside')
  expect(requests.some((r) => r.url === '/api/tasks')).toBe(false)
  await user.click(btn('打开任务 outside'))
  await ready('回复讨论')
  expect(requests.filter((r) => r.url === '/api/tasks/outside')).toHaveLength(1)
  expect(requests.filter((r) => r.url === '/api/repos/archive')).toHaveLength(1)
})
it('handles kind and snapshot filters independently, safely encoding opaque pagination and resetting it on scope change', async () => {
  const { user, reads } = mount({
    inbox: (params) => {
      if (params.has('repo_id')) return Response.json(empty)
      return Response.json({
        ...standard,
        counts: { ...counts, reply: 12, revise: 1 },
        items: [params.has('cursor') ? { ...entry, task_id: 'second' } : entry],
        next_cursor: params.has('cursor') ? null : cursor,
      })
    },
  })
  await ready('打开任务 outside')
  expect(btn('全部待办').textContent).toContain('13')
  expect(btn('上一页').hasAttribute('disabled')).toBe(true)
  await user.click(btn('待回复'))
  await waitFor(() => expect(reads()).toHaveLength(2))
  expect(btn('待回复').getAttribute('aria-pressed')).toBe('true')
  await user.click(await ready('下一页'))
  await ready('打开任务 second')
  expect(Object.fromEntries(reads().at(-1)!.params)).toEqual({ kind: 'reply', limit: '10', cursor })
  expect(location.hash).not.toContain('cursor')
  expect(btn('下一页').hasAttribute('disabled')).toBe(true)
  expect(btn('待回复').textContent).toContain('12')
  await user.click(btn('上一页'))
  await ready('打开任务 outside')
  expect(reads().at(-1)!.params.has('cursor')).toBe(false)
  await user.click(btn('下一页'))
  await ready('打开任务 second')
  await user.click(btn('当前快照'))
  await screen.findByText('暂无待回复任务')
  expect(Object.fromEntries(reads().at(-1)!.params)).toEqual({
    kind: 'reply',
    repo_id: recent.id,
    limit: '10',
  })
  expect(btn('上一页').hasAttribute('disabled')).toBe(true)
})
it('isolates the demo identity, defaulting an unavailable category to all without reusing old rows', async () => {
  const { user, reads } = mount({
    start: 'page=inbox&kind=reply',
    inbox: (_, __, reviewer) =>
      Response.json(
        reviewer
          ? {
              ...standard,
              items: [{ ...entry, task_id: 'fresh', kind: 'review', thread_id: null, reply_count: 0 }],
              counts: { ...empty.counts, review: 1 },
            }
          : standard,
      ),
  })
  await ready('打开任务 outside')
  await user.click(btn('切换收件箱身份'))
  await user.click(btn('切换为评审人'))
  await ready('打开任务 fresh')
  expect(reads().at(-1)!.headers.get('X-Demo-Role')).toBe('reviewer')
  expect(reads().at(-1)!.params.get('kind')).toBe('all')
  expect(btn('全部待办').getAttribute('aria-pressed')).toBe('true')
  expect(screen.queryByRole('button', { name: '待回复' })).toBeNull()
  expect(screen.queryByRole('button', { name: '打开任务 outside' })).toBeNull()
  expect(btn('待评审').textContent).toContain('1')
})
it('offers manual refresh and retries without a repository, and never reloads the queue on window focus', async () => {
  const { user, reads } = mount({
    start: 'page=inbox',
    noRepos: true,
    inbox: (_, i) =>
      i === 1
        ? Response.json({ detail: '暂不可用' }, { status: 503 })
        : Response.json(i === 2 ? standard : empty),
  })
  await screen.findByText('暂不可用')
  expect(btn('当前快照').hasAttribute('disabled')).toBe(true)
  await user.click(btn('重试'))
  await ready('打开任务 outside')
  await act(async () => {
    window.dispatchEvent(new Event('focus'))
    document.dispatchEvent(new Event('visibilitychange'))
  })
  expect(reads()).toHaveLength(2)
  await user.click(btn('刷新收件箱'))
  await screen.findByText('暂无待办任务')
  expect(reads()).toHaveLength(3)
})
it('ignores a late response for the previous filter', async () => {
  let finish!: (value: Response) => void
  const pending = new Promise<Response>((resolve) => {
    finish = resolve
  })
  const { user, reads } = mount({ inbox: (_, i) => (i === 1 ? pending : Response.json(empty)) })
  await user.click(await ready('待返修'))
  await screen.findByText('暂无待返修任务')
  expect(reads()[0].signal?.aborted).toBe(true)
  await act(async () => finish(Response.json(standard)))
  expect(screen.queryByRole('button', { name: '打开任务 outside' })).toBeNull()
})
it('rejects off-scope records instead of navigating to a different repository', async () => {
  const { reads } = mount({ start: 'page=inbox&repo=latest%2Brepo&scope=repository' })
  expect((await screen.findByRole('alert')).textContent).toContain('当前身份或筛选范围不一致')
  expect(reads()[0].params.get('repo_id')).toBe(recent.id)
  expect(screen.queryByRole('button', { name: '打开任务 outside' })).toBeNull()
})
it('reports a missing anchored thread without focusing another conversation', async () => {
  mount({ start: 'page=task&repo=archive&task=outside&thread_id=missing' })
  await screen.findByText(/未找到指定讨论/)
  expect(document.activeElement?.id).not.toContain('thread-')
})

it('shows external proposals distinctly without dropping mixed inbox pages', async () => {
  mount({
    inbox: () =>
      Response.json({
        ...standard,
        items: [entry, { ...entry, task_id: 'imported', mode: 'external' }],
        counts: { ...counts, reply: 2 },
      }),
  })
  const item = await screen.findByRole('button', { name: '打开任务 imported' })
  expect(within(item).getByText('外部补丁')).toBeTruthy()
  expect(screen.getByText('示例回放')).toBeTruthy()
})
