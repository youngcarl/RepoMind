import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import { verifyDependencies } from './DependencyChanges'
import type { DependencyChanges, DependencyDelta } from './api'
import { type Change, type Repo, type Comparison, type Impact, createApi } from './api'

const edited = 'shop/pricing.py',
  added = 'shop/new + tax.py',
  missing = 'tests/test_removed.py',
  moved = 'tests/test_after.py',
  from = 'tests/test_before.py'
function snapshot(id: string, paths: string[]): Repo {
  return {
    id,
    name: 'repo-' + id,
    revision: id.repeat(12),
    sample: id === 'a',
    created_at: id === 'a' ? '2026-01-01' : '2026-01-02',
    files: paths.map((path) => ({ path, language: 'Python', lines: 1 })),
    edges: [],
    symbols: 0,
  }
}
const base = snapshot('a', [missing, from, edited]),
  head = snapshot('b', [added, moved, edited])
const changes: Change[] = [
  { kind: 'added', path: added, old_path: null, old_lines: 0, new_lines: 1 },
  { kind: 'deleted', path: missing, old_path: null, old_lines: 1, new_lines: 0 },
  { kind: 'modified', path: edited, old_path: null, old_lines: 1, new_lines: 1 },
  { kind: 'renamed', path: moved, old_path: from, old_lines: 1, new_lines: 1 },
]
function impact(roots: string[], tests: string[]): Impact {
  return { roots, tests, unsupported: [], dependencies: [], affected: [] }
}
const summary: Comparison = {
  base,
  head,
  changes,
  counts: { modified: 1, deleted: 1, added: 1, renamed: 1, unchanged: 0 },
  before: impact([missing, from, edited], [missing, from]),
  after: impact([moved, edited, added], [moved]),
  tests: [missing, from, moved],
}
const button = (name: string) => screen.getByRole('button', { name })
const waitButton = (name: string) => screen.findByRole('button', { name })
const json = (data: unknown) => Response.json(data)

function mount({
  single = false,
  demo = true,
  reviewer = false,
  dependencies = undefined as
    ((url: string, signal: AbortSignal) => Response | Promise<Response>) | undefined,
  hash = '#page=compare&base=a&head=b',
} = {}) {
  const calls: { url: string; method: string; body?: BodyInit | null }[] = []
  let snapshots = single ? [base] : [head, base]
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    calls.push({ url, method: opts.method || 'GET', body: opts.body })
    if (url === '/api/session')
      return json({
        demo,
        actor: 'Alex',
        workspace: 'Studio',
        role: reviewer ? 'reviewer' : 'developer',
        remote_enabled: false,
        model: null,
        verification_enabled: false,
      })
    if (url === '/api/repos') return json(snapshots)
    if (url === '/api/tasks') return json([])
    if (url === '/api/repos/a/example' && opts.method === 'POST') {
      snapshots = [head, base]
      return json(head)
    }
    if (url.startsWith('/api/compare/dependencies?') && dependencies)
      return dependencies(url, opts.signal!)
    if (url === '/api/compare?base=a&head=b') return json(summary)
    if (url === '/api/compare?base=b&head=a')
      return json({
        ...summary,
        base: head,
        head: base,
        changes: [],
        counts: { modified: 0, deleted: 0, added: 0, renamed: 0, unchanged: 3 },
      })
    if (url.startsWith('/api/compare/diff?base=a&head=b&path=')) {
      const path = decodeURIComponent(url.split('&path=')[1])
      if (path === added) return json({ diff: '', omitted: true, reason: '超出预览大小限制' })
      return json({
        diff: '--- a/' + path + '\n+++ b/' + path + '\n@@ -1 +1 @@\n-before\n+after\n',
        omitted: false,
        reason: null,
      })
    }
    if (url.includes('/source?path='))
      return json({ path: '', content: url.includes('/repos/a/') ? 'BASE' : 'HEAD' })
    throw Error('Unexpected request: ' + url)
  })
  window.history.replaceState(null, '', '/' + hash)
  render(<App />)
  return {
    calls,
    user: userEvent.setup(),
    diffs: () => calls.filter((c) => c.url.includes('/compare/diff?')),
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
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('loads a second sample only on a developer action and opens the actual pair', async () => {
  const { calls, user, diffs } = mount({ single: true, hash: '' })
  await user.click(await waitButton('快照对比'))
  const sample = await waitButton('载入示例对比')
  expect(calls.some((c) => c.method === 'POST')).toBe(false)
  await user.click(sample)
  await screen.findByText('after')
  expect(calls.filter((c) => c.method === 'POST')).toEqual([
    { url: '/api/repos/a/example', method: 'POST', body: '{}' },
  ])
  expect(window.location.hash).toContain('base=a&head=b')
  expect(diffs().map((c) => c.url)).toEqual(['/api/compare/diff?base=a&head=b&path=shop%2Fpricing.py'])
})
it('offers import, not the synthetic second version, in team mode', async () => {
  mount({ single: true, demo: false })
  await screen.findByText('还需一份快照')
  expect(button('导入快照')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '载入示例对比' })).toBeNull()
})
it('swaps IDs without showing the old response in the new direction', async () => {
  const { user } = mount()
  await screen.findByText('after')
  await user.click(button('交换快照'))
  await screen.findByText('两份快照的文件内容和路径一致。')
  const picker = (name: string) => (screen.getByRole('combobox', { name }) as HTMLSelectElement).value
  expect(picker('基准快照')).toBe('b')
  expect(picker('目标快照')).toBe('a')
  expect(window.location.hash).toContain('base=b&head=a')
})
it('does not request the wrong pair when a link points outside the current workspace', async () => {
  const { calls } = mount({ hash: '#page=compare&base=absent&head=a' })
  await waitButton('重新选择快照')
  expect(calls.some((c) => c.url.startsWith('/api/compare'))).toBe(false)
})
it('searches old paths locally and opens rename origin without fetching a fabricated diff', async () => {
  const { calls, user, diffs } = mount()
  await screen.findByText('after')
  await user.type(screen.getByRole('searchbox', { name: '筛选变更文件' }), 'before')
  await user.click(button('查看变更 ' + moved))
  await screen.findByText('文件重命名')
  expect(diffs()).toHaveLength(1)
  expect(window.location.hash).toContain('path=tests%2Ftest_after.py')
  await user.click(button('基准源码'))
  await screen.findByText('BASE')
  expect(calls.at(-1)?.url).toBe('/api/repos/a/source?path=tests%2Ftest_before.py')
})
it('opens the target source from a deep link to a rename and never requests a diff', async () => {
  const { calls, diffs, user } = mount({
    hash: '#page=compare&base=a&head=b&path=tests%2Ftest_after.py&filter=renamed',
  })
  await screen.findByText('文件重命名')
  await user.click(button('目标源码'))
  await screen.findByText('HEAD')
  expect(calls.at(-1)?.url).toBe('/api/repos/b/source?path=tests%2Ftest_after.py')
  expect(diffs()).toHaveLength(0)
})
it('uses the right side for additions, the old side for deletions and preserves the server omission reason', async () => {
  const { user, diffs } = mount()
  await screen.findByText('after')
  await user.click(button('新增'))
  await screen.findByText('超出预览大小限制')
  expect(diffs().at(-1)?.url).toContain('&path=shop%2Fnew%20%2B%20tax.py')
  expect(screen.queryByRole('button', { name: '基准源码' })).toBeNull()
  await user.click(button('删除'))
  await screen.findByText('before')
  expect(screen.queryByRole('button', { name: '目标源码' })).toBeNull()
  await user.click(button('基准源码'))
  await screen.findByText('BASE')
  expect(window.location.hash).toContain('path=tests%2Ftest_removed.py')
})
it('renders evidence and candidates for both snapshots without fetching diffs', async () => {
  const { user, diffs } = mount({ hash: '#page=compare&base=a&head=b&tab=impact' })
  const left = await screen.findByRole('region', { name: '基准影响' })
  expect(within(left).getByRole('button', { name: '选择变更文件 ' + from })).toBeTruthy()
  const right = screen.getByRole('region', { name: '目标影响' })
  expect(within(right).getByRole('button', { name: '选择变更文件 ' + moved })).toBeTruthy()
  await user.click(button('候选测试'))
  await screen.findByRole('region', { name: '候选测试文件' })
  expect(screen.queryByRole('button', { name: '目标源码 ' + from })).toBeNull()
  await user.click(button('目标源码 ' + moved))
  await screen.findByText('HEAD')
  expect(diffs()).toHaveLength(0)
})
const empty: DependencyDelta = {
  edge_count: 0,
  edges: [],
  pair_count: 0,
  group_count: 0,
  cycles: [],
}
const dependencies: DependencyChanges = {
  base,
  head,
  renamed: 1,
  added: {
    edge_count: 2,
    edges: [
      { source: edited, target: added },
      { source: added, target: edited },
    ],
    pair_count: 1,
    group_count: 1,
    cycles: [{ size: 2, pairs: 1, loop: [edited, added, edited] }],
  },
  removed: {
    edge_count: 2,
    edges: [
      { source: missing, target: from },
      { source: from, target: missing },
    ],
    pair_count: 1,
    group_count: 1,
    cycles: [{ size: 2, pairs: 1, loop: [from, missing, from] }],
  },
}

it('only checks imports on demand and links the directed cycle to target source', async () => {
  const { calls, user } = mount({ reviewer: true, dependencies: () => json(dependencies) })
  const trigger = await waitButton('检查依赖变化')
  expect(calls.some((c) => c.url.includes('/compare/dependencies'))).toBe(false)
  trigger.focus()
  await user.keyboard('{Enter}')
  const results = within(await screen.findByRole('dialog', { name: '依赖变化' }))
  const side = within(await results.findByRole('region', { name: '新增依赖' }))
  const path = within(side.getByRole('list', { name: '循环路径 1' }))
  expect(path.getAllByRole('button').map((el) => el.textContent)).toEqual([edited, added, edited])
  expect(side.getByText('1 对新增互达')).toBeTruthy()
  expect(results.getByText('已对齐 1 个纯改名文件')).toBeTruthy()
  expect(results.getByText(/静态结果不代表运行时/)).toBeTruthy()
  expect(results.getByText(/每个文件最多 32 条导入/)).toBeTruthy()
  expect(calls.filter((c) => c.url.includes('/compare/dependencies'))).toEqual([
    { url: '/api/compare/dependencies?base=a&head=b', method: 'GET', body: undefined },
  ])
  await user.click(path.getByRole('button', { name: '目标源码 ' + added }))
  await screen.findByText('HEAD')
  expect(calls.at(-1)?.url).toBe('/api/repos/b/source?path=shop%2Fnew%20%2B%20tax.py')
})

it('routes removed import edges and dissolved cycles to the base snapshot only', async () => {
  const { calls, user } = mount({ demo: false, dependencies: () => json(dependencies) })
  await user.click(await waitButton('检查依赖变化'))
  const prior = within(await screen.findByRole('region', { name: '移除依赖' }))
  expect(prior.getByText('1 对解除互达')).toBeTruthy()
  expect(prior.queryByRole('button', { name: '目标源码 ' + moved })).toBeNull()
  const edges = within(prior.getByRole('region', { name: '移除导入' }))
  expect(edges.getAllByRole('listitem')).toHaveLength(2)
  await user.click(edges.getAllByRole('button', { name: '基准源码 ' + from })[0])
  await screen.findByText('BASE')
  expect(calls.at(-1)?.url).toBe('/api/repos/a/source?path=tests%2Ftest_before.py')
})

it('cancels the old dependency request on close and ignores its result after swapping', async () => {
  let resolve!: (response: Response) => void
  let prior!: AbortSignal
  const { user } = mount({
    dependencies: (url, signal) => {
      if (url.endsWith('base=b&head=a'))
        return json({ base: head, head: base, added: empty, removed: empty, renamed: 0 })
      prior = signal
      return new Promise<Response>((r) => {
        resolve = r
      })
    },
  })
  await user.click(await waitButton('检查依赖变化'))
  await screen.findByText('正在检查依赖变化…')
  await user.click(button('关闭'))
  expect(prior.aborted).toBe(true)
  await user.click(button('交换快照'))
  await screen.findByText('两份快照的文件内容和路径一致。')
  expect(screen.queryByRole('dialog')).toBeNull()
  await user.click(button('检查依赖变化'))
  resolve(json(dependencies))
  await screen.findByText('未发现静态导入或循环关系变化。')
  expect(screen.queryByText('1 对新增互达')).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('does not expose source links from the wrong revision and recovers on retry', async () => {
  let tries = 0
  const { user } = mount({
    dependencies: () =>
      json(tries++ ? dependencies : { ...dependencies, base: { ...base, revision: 'stale' } }),
  })
  await user.click(await waitButton('检查依赖变化'))
  const result = within(await screen.findByRole('dialog', { name: '依赖变化' }))
  expect((await result.findByRole('alert')).textContent).toContain('与所选快照不一致')
  expect(result.queryByRole('region', { name: '新增依赖' })).toBeNull()
  await user.click(result.getByRole('button', { name: '重试' }))
  await result.findByText('1 对新增互达')
  expect(tries).toBe(2)
})

it('only accepts closed, in-snapshot paths with consistent pair totals and unique edges', () => {
  const edge = { source: edited, target: added }
  const invalid: Partial<DependencyDelta>[] = [
    { edges: [edge, edge] },
    { edges: [edge, { source: edited, target: edited }] },
    {
      edges: [
        { source: added, target: moved },
        { source: added, target: edited },
      ],
    },
    { edges: [], edge_count: 0 },
    { edges: [edge, { source: edited, target: missing }] },
    { cycles: [{ size: 2, pairs: 1, loop: [added, edited, moved] }] },
    { cycles: [{ size: 2, pairs: 1, loop: [added, from, added] }] },
    { cycles: [{ size: 3, pairs: 1, loop: [added, edited, edited, added] }] },
    { pair_count: 2 },
    { edge_count: -1 },
    { group_count: 0 },
  ]
  for (const change of invalid) {
    expect(() =>
      verifyDependencies({ ...dependencies, added: { ...dependencies.added, ...change } }, base, head),
    ).toThrow('与所选快照不一致')
  }
  expect(() =>
    verifyDependencies({ ...dependencies, removed: dependencies.added }, base, head),
  ).toThrow()
  expect(() => verifyDependencies({ ...dependencies, head: base }, base, head)).toThrow()
})

it('counts changes beyond the bounded representative loops and first forty edges', () => {
  const files = Array.from({ length: 23 }, (_, i) => i + '.py')
  const large = snapshot('c', files)
  const cycles = Array.from({ length: 8 }, (_, i) => ({
    size: 2,
    pairs: 1,
    loop: [files[i * 2], files[i * 2 + 1], files[i * 2]],
  }))
  const edges = files
    .flatMap((source, i) => files.slice(i + 1).map((target) => ({ source, target })))
    .slice(0, 40)
  const added = { edge_count: 70, edges, group_count: 9, pair_count: 9, cycles }
  const data = { base, head: large, renamed: 0, added, removed: empty }
  expect(verifyDependencies(data, base, large)).toBe(data)
  expect(() =>
    verifyDependencies({ ...data, added: { ...added, edges: edges.slice(1) } }, base, large),
  ).toThrow()
  expect(() =>
    verifyDependencies({ ...data, added: { ...added, cycles: cycles.slice(1) } }, base, large),
  ).toThrow()
})

it('uses the active API identity for the ZIP and never puts credentials in the report URL', async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const original = URL.createObjectURL
  Object.defineProperty(URL, 'createObjectURL', { value: () => 'blob:test', configurable: true })
  const request = vi.fn(
    async (_url: string, _opts: RequestInit) =>
      new Response('zip', { headers: { 'Content-Type': 'application/zip' } }),
  )
  vi.stubGlobal('fetch', request)
  try {
    await createApi({ key: 'test-only' }, () => {}).compareReport('base-1', 'head-2')
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1))
    const [url, opts] = request.mock.calls[0]
    expect(url).toBe('/api/compare/report?base=base-1&head=head-2')
    expect(new Headers(opts.headers).get('Authorization')).toBe('Bearer test-only')
  } finally {
    Object.defineProperty(URL, 'createObjectURL', { value: original, configurable: true })
  }
})
