import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, act, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  ApiContext,
  createApi,
  example,
  type ContextPreview,
  type PinnedWindow,
  type Repo,
  type BudgetPlan,
  type RehearsalResult,
  type Session,
  type PreviewInput,
  type ContextCoverage,
  type CoverageCandidate,
} from './api'
import { budgetMatches } from './Rehearsal'
import { PreviewPanel, validatePreview } from './ContextPreview'
import { Composer } from './Dialogs'
import { quotaFixture } from './quota-fixture'

const paths = ['shop/b.py', 'shop/sub/a.py', 'shopper/owner.py', 'tests/test_owner.py']
const repo: Repo = {
  id: 'snapshot',
  name: 'sample',
  revision: 'baseline',
  sample: true,
  created_at: '2026-01-01',
  symbols: 4,
  edges: [],
  files: paths.map((path) => ({ path, lines: 4, language: 'Python' })),
}
const session: Session = {
  workspace: 'Studio',
  actor: 'dev',
  role: 'developer',
  demo: false,
  remote_enabled: true,
  model: 'fixture',
  verification_enabled: false,
}
const prompt = '补充订单边界用例'
const baseline: ContextPreview = {
  digest: 'digest-v1',
  revision: repo.revision,
  provider: 'openai',
  model: 'fixture',
  file_count: paths.length,
  excluded_paths: [],
  inventory: paths,
  candidate_tests: [paths[3]],
  import_edges: [[paths[3], paths[2]]],
  evidence: [
    {
      path: paths[2],
      start: 1,
      end: 3,
      symbol: 'charge',
      snippet: 'return "<img src=x onerror=oops()>"',
    },
  ],
  limits: { files: 6, characters: 26000, per_file: 11000 },
}

function reply(input: PreviewInput) {
  const allowed = new Set(paths.filter((path) => !input.excluded_paths.includes(path)))
  return Response.json({
    ...baseline,
    excluded_paths: input.excluded_paths,
    inventory: [...allowed],
    candidate_tests: baseline.candidate_tests.filter((path) => allowed.has(path)),
    import_edges: baseline.import_edges.filter((pair) => pair.every((p) => allowed.has(p))),
    evidence: baseline.evidence.filter((ref) => allowed.has(ref.path)),
  })
}
function pending() {
  let resolve!: (value: Response) => void
  const promise = new Promise<Response>((done) => {
    resolve = done
  })
  return { promise, resolve }
}
const button = (name: string) => screen.getByRole('button', { name })
const check = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement
const consent = () => screen.findByRole('checkbox', { name: '同意远程外发' })

function mount({
  rehearsal = undefined as (() => Response | Promise<Response>) | undefined,
  preview = reply as (input: PreviewInput) => Response | Promise<Response>,
  coverage = undefined as
    ((input: PreviewInput & { context_digest: string }) => Response | Promise<Response>) | undefined,
  status = 503,
  sample = true,
} = {}) {
  const calls: { url: string; body: unknown; headers: Headers; signal?: AbortSignal | null }[] = []
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    if (url === '/api/quota')
      return Response.json(
        status === 429 ? { ...quotaFixture, used: 10, remaining: 0, exhausted: true } : quotaFixture,
      )
    const body = JSON.parse(String(init.body))
    calls.push({ url, body, signal: init.signal, headers: new Headers(init.headers) })
    if (url === '/api/context/rehearsal' && rehearsal) return rehearsal()
    if (url === '/api/context/preview') return preview(body)
    if (url === '/api/context/coverage' && coverage) return coverage(body)
    if (url === '/api/tasks')
      return Response.json({ detail: status === 409 ? '上下文已变化' : '请求未确认' }, { status })
    throw Error('Unexpected request ' + url)
  })
  const client = new QueryClient()
  render(
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={createApi({ key: 'team-test-key' }, () => {})}>
        <Composer repo={{ ...repo, sample }} session={session} done={() => {}} close={() => {}} />
      </ApiContext.Provider>
    </QueryClientProvider>,
  )
  const user = userEvent.setup()
  return {
    calls,
    user,
    submissions: () => calls.filter((c) => c.url === '/api/tasks'),
    begin: async () => {
      if (sample) await user.click(button('远程 Agent'))
      const text = screen.getByRole('textbox', { name: '任务描述' })
      await user.type(text, prompt)
      return text
    },
  }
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
  vi.restoreAllMocks()
})

function payload(
  path: string,
  source_json = Array.from(JSON.stringify({ [path]: ' '.repeat(48) })).length,
  task = prompt,
): BudgetPlan['payload'] {
  const edit_min = 33 + Array.from(JSON.stringify(task)).length + source_json
  const edit_max = edit_min + 10814
  return {
    limit: 48000,
    source_json,
    edit_min,
    edit_max,
    repair_extra_max: 36473 + 6 * (Array.from(JSON.stringify(path)).length - 2),
    state: edit_min > 48000 ? 'over' : edit_max > 48000 ? 'depends' : 'fits',
  }
}

it.each([
  [37186, '预算内', '至少剩余 0'],
  [37187, '取决于计划', '最多超出 1'],
  [48000, '取决于计划', '最多超出 10,814'],
  [48001, '必定超限', '至少超出 1'],
] as const)('shows the JSON boundary at %i without blocking consent', async (min, label, remaining) => {
  const p = payload(whole.path, min - 33 - Array.from(JSON.stringify(prompt)).length)
  const { user, begin, submissions } = mount({
    sample: false,
    rehearsal: () =>
      Response.json({
        ...budget,
        baseline: {
          characters: 10000,
          rows: [{ ...whole, chosen: 10000, source: 10000 }],
          targets: [],
          payload: p,
        },
      }),
  })
  await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button(dry))
  const meter = await screen.findByRole('region', { name: '业务 JSON 预算' })
  expect(meter.textContent).toContain(label)
  expect(meter.textContent).toContain(remaining + ' 字符')
  expect(meter.textContent).toContain('修正最多另增')
  expect(check('同意远程外发').checked).toBe(true)
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(false)
  expect(submissions()).toHaveLength(0)
})

it('validates payload scope, code points, exact JSON bounds and empty windows', () => {
  const task = '😀核对"订单"'
  const props = { repo, scope: baseline, prompt: '  ' + task + '  ' }
  const p = payload(whole.path, 80, task)
  const valid = (value: unknown) =>
    budgetMatches(
      { ...budget, baseline: { ...budget.baseline, payload: value } } as RehearsalResult,
      props,
    )
  expect(valid(p)).toBe(true)
  expect(valid(undefined)).toBe(false)
  for (const change of [
    { state: 'depends' },
    { limit: 47999 },
    { source_json: 79 },
    { edit_min: p.edit_min + 1 },
    { edit_max: p.edit_max - 1 },
    { repair_extra_max: 0 },
  ])
    expect(valid({ ...p, ...change })).toBe(false)
  for (const impossible of [2, 9999, 70.5])
    expect(valid(payload(whole.path, impossible, task))).toBe(false)
  const empty = {
    characters: 0,
    rows: [],
    targets: [],
    payload: { ...payload(whole.path, 2, task), repair_extra_max: 0 },
  }
  expect(
    budgetMatches({ ...budget, baseline: empty }, { ...props, scope: { ...baseline, evidence: [] } }),
  ).toBe(true)
})

it('prefers lower JSON risk before named coverage and rejects a riskier permutation', () => {
  const plan = (
    first: string,
    second: string,
    source_json: number,
    editing: 'none' | 'full',
  ): BudgetPlan => ({
    characters: 10000,
    rows: [
      { ...whole, state: 'whole', path: first, chosen: 10000, source: 10000 },
      { ...whole, state: 'budget', path: second, source: 10000, chosen: 0, start: 0, end: 0 },
    ],
    targets: [{ mention: '订单', path: whole.path, planning: 'none', editing }],
    payload: payload(first, source_json),
  })
  const match = (a: number, b: number) =>
    budgetMatches(
      {
        ...budget,
        permutations: 2,
        baseline: plan(whole.path, paths[1], a, 'full'),
        alternative: plan(paths[1], whole.path, b, 'none'),
      },
      {
        repo,
        prompt,
        scope: {
          ...baseline,
          limits: { ...baseline.limits, characters: 10000 },
          evidence: [...baseline.evidence, { ...baseline.evidence[0], path: paths[1] }],
        },
      },
    )
  expect(match(40000, 20000)).toBe(true)
  expect(match(50000, 40000)).toBe(true)
  expect(match(20000, 40000)).toBe(false)
})
const dry = '试算编辑预算'
const whole = { path: paths[2], pinned: false, source: 48, chosen: 48, start: 1, end: 4, state: 'whole' }
const budget = {
  digest: baseline.digest,
  permutations: 1,
  omitted: 0,
  unresolved: 0,
  baseline: { payload: payload(whole.path), characters: 48, rows: [whole], targets: [] },
  alternative: null,
}
it('runs a read-only budget check on demand and resets authorization only on an explicit pin', async () => {
  const { user, begin, calls, submissions } = mount({
    rehearsal: () => Response.json(budget),
    sample: false,
  })
  await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  expect(calls).toHaveLength(1)
  await user.click(button(dry))
  const result = within(await screen.findByRole('region', { name: '编辑预算试算' }))
  expect(calls[1].url).toBe('/api/context/rehearsal')
  expect(calls[1].body).toEqual({
    repo_id: repo.id,
    prompt,
    excluded_paths: [],
    context_digest: baseline.digest,
  })
  expect(result.getByText('全文')).toBeTruthy()
  expect(result.getByText(/不代表模型实际选择/)).toBeTruthy()
  expect(check('同意远程外发').checked).toBe(true)
  await user.click(result.getByRole('button', { name: '固定试算文件 ' + paths[2] }))
  expect(screen.queryByRole('region', { name: '编辑预算试算' })).toBeNull()
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  expect(submissions()).toHaveLength(0)
})

it('isolates alternative preview order from the task request and coverage', async () => {
  const alt = { ...whole, path: paths[1] }
  const cut = (row: typeof whole) => ({ ...row, state: 'budget', start: 0, end: 0, chosen: 0 })
  const target = { path: paths[1], mention: '订单', planning: 'partial', editing: 'none' }
  const { user, begin, calls, submissions } = mount({
    sample: false,
    preview: () =>
      Response.json({
        ...baseline,
        limits: { ...baseline.limits, characters: 48 },
        evidence: [...baseline.evidence, { ...baseline.evidence[0], path: paths[1] }],
      }),
    rehearsal: () =>
      Response.json({
        ...budget,
        permutations: 2,
        baseline: {
          payload: payload(whole.path),
          characters: 48,
          rows: [whole, cut(alt)],
          targets: [target],
        },
        alternative: {
          characters: 48,
          payload: payload(alt.path),
          rows: [alt, cut(whole)],
          targets: [{ ...target, editing: 'full' }],
        },
      }),
  })
  await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button(dry))
  await user.click(await screen.findByRole('button', { name: '备选顺序' }))
  expect(button('备选顺序').getAttribute('aria-pressed')).toBe('true')
  expect(screen.getByText('完整覆盖')).toBeTruthy()
  expect(
    within(screen.getByRole('region', { name: '文件窗口' })).getAllByRole('listitem')[0].textContent,
  ).toContain(paths[1])
  expect(calls.length).toBe(2)
  expect(submissions()).toHaveLength(0)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()[0].body).toEqual({
    repo_id: repo.id,
    prompt,
    mode: 'remote',
    context_digest: baseline.digest,
    confirm_remote: true,
    excluded_paths: [],
  })
})

it('hides stale and out-of-scope estimates, allows retry and cancels on prompt change', async () => {
  const late = pending()
  let tries = 0
  const { user, begin, calls, submissions } = mount({
    sample: false,
    rehearsal: () =>
      ++tries === 1
        ? Response.json({ ...budget, digest: 'stale' })
        : tries === 2
          ? Response.json({
              ...budget,
              baseline: { ...budget.baseline, rows: [{ ...whole, path: 'private.py' }] },
            })
          : late.promise,
  })
  const text = await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button(dry))
  await user.click(await screen.findByRole('button', { name: '重新试算' }))
  await user.click(await screen.findByRole('button', { name: '重新试算' }))
  expect(screen.queryByText(/private.py/)).toBeNull()
  expect(check('同意远程外发').checked).toBe(true)
  await user.type(text, '变动')
  expect(calls.at(-1)?.signal?.aborted).toBe(true)
  await act(async () => late.resolve(Response.json(budget)))
  expect(screen.queryByRole('region', { name: '编辑预算试算' })).toBeNull()
  expect(submissions()).toHaveLength(0)
})

it('expands only exact directory descendants and transmits the preview-bound authorization', async () => {
  const { user, begin, calls, submissions } = mount({ sample: false })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(check('排除目录 shop/'))
  expect(check('排除文件 shop/sub/a.py').checked).toBe(true)
  expect(check('排除文件 shopper/owner.py').checked).toBe(false)
  await user.click(check('排除文件 shop/b.py'))
  expect(check('排除目录 shop/').indeterminate).toBe(true)
  await user.click(check('排除目录 shop/'))
  expect(calls.length).toBe(0)
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  await user.click(button('预览外发内容'))
  const permission = await consent()
  expect(calls[0].url).toBe('/api/context/preview')
  expect(calls[0].body).toEqual({ repo_id: repo.id, prompt, excluded_paths: paths.slice(0, 2) })
  expect(calls[0].headers.get('Authorization')).toBe('Bearer team-test-key')
  expect(submissions()).toHaveLength(0)
  const panel = within(screen.getByRole('region', { name: '外发预览' }))
  expect(panel.getByText('26,000 字符')).toBeTruthy()
  expect(panel.getByText(/<img src=x/)).toBeTruthy()
  expect(document.querySelector('.context-entries img')).toBeNull()
  await user.click(button('候选路径'))
  expect(panel.queryByText(paths[0])).toBeNull()
  expect(panel.getByText(paths[2])).toBeTruthy()
  await user.click(button('导入关系'))
  expect(panel.getByText(paths[3])).toBeTruthy()
  await user.click(button('已排除'))
  expect(panel.getByText(paths[1])).toBeTruthy()
  await user.click(permission)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()[0].body).toEqual({
    repo_id: repo.id,
    mode: 'remote',
    prompt,
    confirm_remote: true,
    context_digest: baseline.digest,
    excluded_paths: paths.slice(0, 2),
  })
})

it('invalidates consent, preview and the uncertain request key on each scope or prompt edit', async () => {
  const { user, begin, submissions } = mount()
  const text = await begin()
  async function submit() {
    await user.click(button('预览外发内容'))
    await user.click(await consent())
    await user.click(button('提交远程任务'))
    await screen.findByText('请求未确认')
  }
  await submit()
  await user.click(button('调整外发范围'))
  await user.click(check('排除文件 shop/b.py'))
  expect(screen.queryByRole('region', { name: '外发预览' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  await submit()
  await user.type(text, '。')
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  await submit()
  const keys = submissions().map((call) => call.headers.get('Idempotency-Key'))
  expect(new Set(keys).size).toBe(3)
})
it('ignores stale preview responses even after an edit followed by an undo', async () => {
  const slow = pending(),
    fast = pending()
  const response = vi.fn().mockReturnValueOnce(slow.promise).mockReturnValueOnce(fast.promise)
  const { user, calls, begin } = mount({ preview: response })
  const text = await begin()
  await user.click(button('预览外发内容'))
  await user.type(text, 'a{Backspace}')
  expect(calls[0].signal?.aborted).toBe(true)
  await user.click(button('预览外发内容'))
  await act(async () => fast.resolve(Response.json({ ...baseline, digest: 'new-scope' })))
  await user.click(await consent())
  await act(async () => slow.resolve(Response.json({ ...baseline, digest: 'stale-scope' })))
  expect(screen.queryByText('stale-scope')).toBeNull()
  expect(check('同意远程外发').checked).toBe(true)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(calls.at(-1)?.body).toMatchObject({ context_digest: 'new-scope' })
})
it('requires a new preview and consent after a scope conflict', async () => {
  const { user, begin } = mount({ status: 409 })
  await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button('提交远程任务'))
  await screen.findByText('上下文已变化')
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  await user.click(button('预览外发内容'))
  expect(((await consent()) as HTMLInputElement).checked).toBe(false)
})
it('fails closed when the response includes an excluded path', async () => {
  const { user, begin, submissions } = mount({
    preview: (input) => Response.json({ ...baseline, excluded_paths: input.excluded_paths }),
  })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(check('排除文件 shop/b.py'))
  await user.click(button('预览外发内容'))
  await screen.findByText(/预览与所选快照/)
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(submissions()).toHaveLength(0)
})

const pin = (path: string) => button('固定文件 ' + path)
const windowFor = (path: string) => ({
  path,
  start: 1,
  end: 2,
  truncated: false,
  text: '    🚀 <img src=x>\n  return 0\n',
})
const splitMarker = '\n# ... [RepoMind: omitted source lines; do not match across this gap] ...\n'
const splitWindow: PinnedWindow = {
  path: paths[2],
  truncated: true,
  start: 1,
  end: 4,
  parts: [
    [0, 2],
    [4, 7],
  ],
  line_ranges: [
    [1, 1],
    [3, 4],
  ],
  text: ['🚀\n', 'x\nz'].join(splitMarker),
}
const splitPreview = (item: PinnedWindow): ContextPreview => ({
  ...baseline,
  pinned_paths: [item.path],
  pinned_windows: [item],
})

it('discloses separate original lines with code point offsets, never sending the excerpts on submit', async () => {
  const { user, begin, submissions } = mount({ preview: () => Response.json(splitPreview(splitWindow)) })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(pin(paths[2]))
  await user.click(button('预览外发内容'))
  const permission = await consent()
  const toggle = button('查看固定窗口 ' + paths[2])
  expect(toggle.textContent).toContain('2 段 · 第 1 行、第 3–4 行')
  expect(toggle.textContent).not.toContain('第 1–4 行')
  await user.click(toggle)
  const panel = screen.getByRole('region', { name: '固定窗口 ' + paths[2] })
  expect(panel.textContent).toContain('不能跨段替换')
  expect(panel.textContent).not.toContain('连续原文')
  expect(panel.textContent).not.toContain('omitted source lines')
  expect(Array.from(panel.querySelectorAll('pre'), (el) => el.textContent)).toEqual(['🚀\n', 'x\nz'])
  await user.click(permission)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()[0].body).not.toHaveProperty('pinned_windows')
})

it('shows all three ranges, including an interior excerpt and blank lines, on the historical panel', async () => {
  const pieces = ['🚀\n\n', 'b\n', '<img>\n']
  const data = splitPreview({
    ...splitWindow,
    start: 2,
    end: 8,
    parts: [
      [2, 5],
      [8, 10],
      [15, 21],
    ],
    line_ranges: [
      [2, 3],
      [5, 5],
      [8, 8],
    ],
    text: pieces.join(splitMarker),
  })
  validatePreview(data, { ...repo, files: repo.files.map((f) => ({ ...f, lines: 9 })) }, [], [paths[2]])
  render(<PreviewPanel data={data} historical />)
  const toggle = button('查看固定窗口 ' + paths[2])
  expect(toggle.textContent).toContain('3 段 · 第 2–3 行、第 5 行、第 8 行')
  await userEvent.setup().click(toggle)
  const panel = screen.getByRole('region', { name: '固定窗口 ' + paths[2] })
  expect(Array.from(panel.querySelectorAll('pre'), (el) => el.textContent)).toEqual(pieces)
  expect(panel.querySelector('img')).toBeNull()
})

it('counts separator characters in the original per-file and total limits', () => {
  const data = splitPreview(splitWindow)
  const size = Array.from(splitWindow.text).length
  const preview = { ...data, limits: { ...data.limits, characters: size, per_file: size } }
  const check = (value: ContextPreview) => validatePreview(value, repo, [], [paths[2]])
  check(preview)
  expect(() => check({ ...data, limits: { ...data.limits, characters: size - 1 } })).toThrow(
    /预览与所选快照/,
  )
  expect(() => check({ ...data, limits: { ...data.limits, per_file: size - 1 } })).toThrow(
    /预览与所选快照/,
  )
})

it.each([
  ['missing offsets', { parts: undefined }],
  ['missing lines', { line_ranges: undefined }],
  ['non-array lines', { line_ranges: null }],
  ['single part', { parts: [[0, 2]], line_ranges: [[1, 1]], end: 1, text: '🚀\n' }],
  [
    'extra offsets',
    {
      parts: [
        [0, 2],
        [4, 7],
        [11, 13],
      ],
    },
  ],
  [
    'invalid pair',
    {
      parts: [
        [0, 2, 3],
        [4, 7],
      ],
    },
  ],
  [
    'non-integer offset',
    {
      parts: [
        [0, 2],
        [4.5, 7.5],
      ],
    },
  ],
  ['invalid line', { line_ranges: [[1, 1], null] }],
  [
    'offset outside file start',
    {
      parts: [
        [1, 3],
        [4, 7],
      ],
    },
  ],
  [
    'overlapping offsets',
    {
      parts: [
        [0, 2],
        [1, 4],
      ],
    },
  ],
  [
    'adjacent offsets',
    {
      parts: [
        [0, 2],
        [2, 5],
      ],
    },
  ],
  [
    'overlapping lines',
    {
      line_ranges: [
        [1, 1],
        [1, 2],
      ],
      end: 2,
    },
  ],
  [
    'adjacent lines',
    {
      line_ranges: [
        [1, 1],
        [2, 3],
      ],
      end: 3,
    },
  ],
  [
    'line count',
    {
      line_ranges: [
        [1, 1],
        [3, 3],
      ],
      end: 3,
    },
  ],
  ['first line', { start: 2 }],
  ['last line', { end: 3 }],
  [
    'past last line',
    {
      end: 5,
      line_ranges: [
        [1, 1],
        [4, 5],
      ],
    },
  ],
  ['incomplete interior line', { text: '🚀x' + splitMarker + 'x\nz' }],
  [
    'incomplete last excerpt',
    {
      end: 3,
      line_ranges: [
        [1, 1],
        [3, 3],
      ],
      text: '🚀\n' + splitMarker + 'xyz',
    },
  ],
  ['wrong separator', { text: splitWindow.text.replace(splitMarker, '...') }],
  [
    'UTF-16 offsets',
    {
      parts: [
        [0, 3],
        [4, 7],
      ],
    },
  ],
  ['unexpected full file', { truncated: false }],
] as const)('rejects inconsistent non-contiguous metadata: %s', (_, changes) => {
  const data = splitPreview({ ...splitWindow, ...changes } as PinnedWindow)
  expect(() => validatePreview(data, repo, [], [paths[2]])).toThrow(/预览与所选快照/)
})

async function previewWithPins(input: PreviewInput) {
  const data: ContextPreview = await reply(input).json()
  const requested = [...(input.pinned_paths ?? [])].reverse()
  return Response.json({
    ...data,
    ...(requested.length && {
      pinned_paths: requested,
      pinned_windows: [...requested].reverse().map(windowFor),
    }),
    evidence: requested.length
      ? requested.map((path) => ({ ...baseline.evidence[0], path }))
      : data.evidence,
  })
}

const control = '检查上下文盲点'
const suggest = '固定候选文件 ' + paths[0]
const candidate: CoverageCandidate = {
  path: paths[0],
  symbol: null,
  start: 1,
  end: 4,
  planning: 'partial',
  reserved: 'none',
  pinned: false,
  can_pin: true,
}
const named = ' b.py Store.price miss'
function report(overrides: Partial<CoverageCandidate> = {}): ContextCoverage {
  return {
    digest: baseline.digest,
    omitted: 3,
    items: [
      {
        mention: 'b.py',
        state: 'unique',
        kind: 'path',
        total: 1,
        candidates: [{ ...candidate, ...overrides }],
      },
      {
        mention: 'Store.price',
        state: 'ambiguous',
        kind: 'symbol',
        total: 2,
        candidates: [
          { ...candidate, path: paths[1], symbol: 'Store.price', planning: 'full' },
          { ...candidate, path: paths[3], symbol: 'Store.price', planning: 'none' },
        ],
      },
      { mention: 'miss', state: 'missing', kind: 'symbol', total: 0, candidates: [] },
    ],
  }
}
it('checks on demand only, binds approved metadata not model content, and reauthorizes a chosen candidate outside inventory', async () => {
  const { user, begin, calls, submissions } = mount({
    preview: async (input) => {
      const data = await (await previewWithPins(input)).json()
      return Response.json({ ...data, inventory: input.pinned_paths ?? [paths[1]] })
    },
    coverage: (input) =>
      Response.json(
        report(input.pinned_paths?.length ? { pinned: true, can_pin: false, reserved: 'full' } : {}),
      ),
  })
  const text = await begin()
  await user.type(text, named)
  expect(screen.queryByRole('button', { name: control })).toBeNull()
  await user.click(button('调整外发范围'))
  await user.click(check('排除文件 ' + paths[2]))
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  const coverage = () => calls.filter((c) => c.url === '/api/context/coverage')
  expect(coverage()).toHaveLength(0)
  await user.click(button(control))
  const panel = within(await screen.findByRole('region', { name: '上下文盲点' }))
  const request = {
    repo_id: repo.id,
    prompt: prompt + named,
    excluded_paths: [paths[2]],
    context_digest: baseline.digest,
  }
  expect(coverage()[0].headers.get('Authorization')).toBe('Bearer team-test-key')
  expect(coverage()[0].body).toEqual(request)
  expect(panel.getByText(/另有 3 项/)).toBeTruthy()
  expect(panel.getByText('唯一匹配')).toBeTruthy()
  expect(panel.getByText('存在歧义')).toBeTruthy()
  expect(panel.getByText('允许范围内未找到')).toBeTruthy()
  expect(panel.getByText(/不代表模型已收到内容/)).toBeTruthy()
  const file = panel.getByRole('article', { name: '点名 b.py' })
  expect(file.textContent).toContain('规划片段 部分覆盖')
  expect(file.textContent).toContain('固定窗口 未覆盖')
  expect(file.textContent).toContain('L1–4')
  expect(panel.getByRole('article', { name: '点名 Store.price' }).textContent).toContain('匹配 2 处')
  expect(panel.queryByText(paths[2])).toBeNull()
  expect(check('同意远程外发').checked).toBe(true)
  await user.click(button(suggest))
  expect(screen.queryByRole('region', { name: '上下文盲点' })).toBeNull()
  expect(screen.queryByRole('region', { name: '外发预览' })).toBeNull()
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(document.activeElement).toBe(button('预览外发内容'))
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  expect(submissions()).toHaveLength(0)
  expect(calls).toHaveLength(2)
  await user.click(button('预览外发内容'))
  expect(((await consent()) as HTMLInputElement).checked).toBe(false)
  expect(coverage()).toHaveLength(1)
  await user.click(button(control))
  const second = within(await screen.findByRole('region', { name: '上下文盲点' }))
  expect(second.getByText('已固定')).toBeTruthy()
  expect(second.queryByRole('button', { name: suggest })).toBeNull()
  expect(coverage()[1].body).toEqual({ ...request, pinned_paths: [paths[0]] })
  await user.click(button('清空固定'))
  expect(screen.queryByRole('region', { name: '上下文盲点' })).toBeNull()
})
it.each(['digest', 'excluded', 'unknown', 'mention', 'pinned', 'range', 'invalid-grade', 'too-many'])(
  'does not disclose mismatched coverage: %s, while maintaining the original valid preview',
  async (problem) => {
    const bad = {
      path: problem === 'excluded' ? paths[2] : problem === 'unknown' ? 'private/other.py' : paths[0],
      symbol: 'private_name',
      ...(problem === 'pinned' && { pinned: true }),
      ...(problem === 'range' && { end: -1 }),
    }
    const coverage = () => {
      const data = report(bad)
      if (problem === 'digest') data.digest = 'another-preview'
      if (problem === 'mention') data.items[0].mention = 'another query'
      if (problem === 'invalid-grade') Object.assign(data.items[0].candidates[0], { planning: 'bogus' })
      if (problem === 'too-many') data.items = Array(17).fill(data.items[0])
      return Response.json(data)
    }
    const { user, begin } = mount({ coverage })
    await user.type(await begin(), named)
    await user.click(button('调整外发范围'))
    await user.click(check('排除文件 ' + paths[2]))
    await user.click(button('预览外发内容'))
    await user.click(await consent())
    await user.click(button(control))
    await screen.findByText(/检查结果与当前预览不一致/)
    expect(screen.queryByText('private_name')).toBeNull()
    expect(screen.queryByRole('region', { name: '上下文盲点' })).toBeNull()
    expect(check('同意远程外发').checked).toBe(true)
    expect(button('提交远程任务').hasAttribute('disabled')).toBe(false)
  },
)
it('cancels a slow check when editing, even if the prompt and digest later become identical', async () => {
  const delayed = pending()
  const { user, begin, calls } = mount({ coverage: () => delayed.promise })
  const input = await begin()
  await user.type(input, named)
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button(control))
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(false)
  await user.type(input, '?{backspace}')
  expect(calls[1].signal?.aborted).toBe(true)
  await user.click(button('预览外发内容'))
  await consent()
  await act(async () => {
    delayed.resolve(Response.json(report()))
    await delayed.promise
  })
  expect(screen.queryByRole('region', { name: '上下文盲点' })).toBeNull()
  expect(check('同意远程外发').checked).toBe(false)
})
it('recovers from optional check failures without disclosing raw server output, and reports a valid empty result', async () => {
  let count = 0
  const { user, begin, submissions } = mount({
    coverage: () =>
      ++count === 1
        ? Response.json({ detail: 'private server detail' }, { status: 500 })
        : Response.json({ digest: baseline.digest, omitted: 0, items: [] }),
  })
  await begin()
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button(control))
  await screen.findByText(/暂时无法检查/)
  expect(screen.queryByText(/private server detail/)).toBeNull()
  await user.click(button(control))
  await screen.findByText(/未识别到明确点名/)
  await user.click(button('提交远程任务'))
  expect(submissions()).toHaveLength(1)
  expect(submissions()[0].body).not.toHaveProperty('items')
})
it('shows empty-file and no-capacity cases without suggesting impossible pins', async () => {
  const { user, begin } = mount({
    preview: previewWithPins,
    coverage: () =>
      Response.json({
        digest: baseline.digest,
        omitted: 0,
        items: [
          {
            mention: 'b.py',
            state: 'unique',
            kind: 'path',
            total: 1,
            candidates: [{ ...candidate, can_pin: false, start: 0, end: 0, planning: 'none' }],
          },
        ],
      }),
  })
  await user.type(await begin(), named)
  await user.click(button('调整外发范围'))
  await user.click(pin(paths[1]))
  await user.click(pin(paths[2]))
  await user.click(button('预览外发内容'))
  await consent()
  await user.click(button(control))
  const panel = within(await screen.findByRole('region', { name: '上下文盲点' }))
  expect(panel.getByText('固定已达上限')).toBeTruthy()
  expect(panel.getByText('空文件')).toBeTruthy()
  expect(panel.queryByRole('button')).toBeNull()
})

it('binds two pins to the exact preview receipt, enforces the cap, and omits empty pins on both endpoints', async () => {
  const { user, begin, calls, submissions } = mount({ preview: previewWithPins })
  await begin()
  await user.click(button('调整外发范围'))
  expect(screen.queryByRole('button', { name: '固定文件 shop/' })).toBeNull()
  await user.click(pin(paths[2]))
  await user.click(pin(paths[0]))
  expect(pin(paths[2]).getAttribute('aria-pressed')).toBe('true')
  expect(pin(paths[1]).hasAttribute('disabled')).toBe(true)
  await user.click(button('预览外发内容'))
  const pins = within(await screen.findByRole('region', { name: '固定关注文件' }))
  expect(pins.getByText(/11,000 字符/)).toBeTruthy()
  expect(pins.getByText(paths[0])).toBeTruthy()
  expect(pins.getByText(paths[2])).toBeTruthy()
  const disclosure = button('查看固定窗口 ' + paths[2])
  expect(disclosure.getAttribute('aria-expanded')).toBe('false')
  await user.click(disclosure)
  const details = pins.getByRole('region', { name: '固定窗口 ' + paths[2] })
  expect(details.querySelector('pre')?.textContent).toBe(windowFor(paths[2]).text)
  expect(details.querySelector('img')).toBeNull()
  expect(disclosure.textContent).toContain('全文')
  expect(disclosure.getAttribute('aria-expanded')).toBe('true')
  await user.click(disclosure)
  expect(pins.queryByRole('region', { name: '固定窗口 ' + paths[2] })).toBeNull()
  expect(calls[0].body).toEqual({
    repo_id: repo.id,
    prompt,
    excluded_paths: [],
    pinned_paths: [paths[0], paths[2]],
  })
  await user.click(await consent())
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()[0].body).toMatchObject({
    pinned_paths: [paths[2], paths[0]],
    confirm_remote: true,
    context_digest: baseline.digest,
  })
  expect(submissions()[0].body).not.toHaveProperty('pinned_windows')
  await user.click(button('清空固定'))
  expect(screen.queryByRole('region', { name: '外发预览' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  await user.click(button('预览外发内容'))
  const next = await consent()
  expect((next as HTMLInputElement).checked).toBe(false)
  expect(calls[2].body).not.toHaveProperty('pinned_paths')
  await user.click(next)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()[1].body).not.toHaveProperty('pinned_paths')
  expect(submissions()[1].headers.get('Idempotency-Key')).not.toBe(
    submissions()[0].headers.get('Idempotency-Key'),
  )
})

it('removes only intersecting pins when excluding hidden descendants and exact files', async () => {
  const { user, begin, calls } = mount({ preview: previewWithPins })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(pin(paths[1]))
  await user.click(pin(paths[2]))
  const search = screen.getByRole('searchbox')
  await user.type(search, 'shop/')
  await user.click(check('排除目录 shop/'))
  expect(screen.getByRole('status').textContent).toContain(paths[1])
  expect(pin(paths[1]).getAttribute('aria-pressed')).toBe('false')
  expect(pin(paths[1]).hasAttribute('disabled')).toBe(true)
  await user.clear(search)
  expect(pin(paths[2]).getAttribute('aria-pressed')).toBe('true')
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  expect(calls[0].body).toMatchObject({ excluded_paths: paths.slice(0, 2), pinned_paths: [paths[2]] })
  await user.click(check('排除文件 ' + paths[2]))
  expect(screen.queryByRole('region', { name: '外发预览' })).toBeNull()
  expect(screen.getByRole('status').textContent).toContain(paths[2])
  await user.click(button('清空排除'))
  expect(pin(paths[2]).getAttribute('aria-pressed')).toBe('false')
})

it('cancels an in-flight preview when a pin changes and keeps stale approvals disabled after undo', async () => {
  const pendingResponse = pending()
  const { user, begin, calls } = mount({ preview: () => pendingResponse.promise })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(button('预览外发内容'))
  await user.click(pin(paths[0]))
  expect(calls[0].signal?.aborted).toBe(true)
  await user.click(button('取消固定 ' + paths[0]))
  await act(async () => pendingResponse.resolve(Response.json(baseline)))
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
})

it.each([
  ['missing pins', { pinned_paths: undefined }],
  ['different pins', { pinned_paths: [paths[3]] }],
  ['duplicate pins', { pinned_paths: [paths[2], paths[2]] }],
  ['missing inventory', { inventory: paths.slice(0, 2) }],
  ['missing windows', { pinned_windows: undefined }],
  ['wrong file', { pinned_windows: [windowFor(paths[1])] }],
  ['invalid range', { pinned_windows: [{ ...windowFor(paths[2]), start: 0 }] }],
  [
    'reversed range',
    { pinned_windows: [{ ...windowFor(paths[2]), start: 2, end: 1, truncated: true }] },
  ],
  ['missing truncation flag', { pinned_windows: [{ ...windowFor(paths[2]), truncated: null }] }],
  [
    'excess Unicode code points',
    { pinned_windows: [{ ...windowFor(paths[2]), text: '🚀'.repeat(11001) }] },
  ],
  ['missing planning evidence', { evidence: [] }],
  ['excess edit budget', { limits: { ...baseline.limits, characters: 26001 } }],
  ['excess file count', { limits: { ...baseline.limits, files: 7 } }],
  ['excess per-file limit', { limits: { ...baseline.limits, per_file: 11001 } }],
] as const)('rejects a preview with %s', async (_, override) => {
  const { user, begin, submissions } = mount({
    preview: () =>
      Response.json({
        ...baseline,
        pinned_paths: [paths[2]],
        pinned_windows: [windowFor(paths[2])],
        ...override,
      }),
  })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(pin(paths[2]))
  await user.click(button('预览外发内容'))
  await screen.findByText(/预览与所选快照/)
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(true)
  expect(submissions()).toHaveLength(0)
})

it('counts code points, not UTF-16 units, at the exact maximum and renders the supplied partial text verbatim', async () => {
  const text = '🚀'.repeat(11000)
  const { user, begin } = mount({
    preview: () =>
      Response.json({
        ...baseline,
        pinned_paths: [paths[2]],
        pinned_windows: [{ ...windowFor(paths[2]), truncated: true, start: 3, end: 3, text }],
      }),
  })
  await begin()
  await user.click(button('调整外发范围'))
  await user.click(pin(paths[2]))
  await user.click(button('预览外发内容'))
  await consent()
  const disclosure = button('查看固定窗口 ' + paths[2])
  expect(disclosure.textContent).toContain('第 3 行 · 11,000 字符 · 局部窗口')
  await user.click(disclosure)
  const panel = screen.getByRole('region', { name: '固定窗口 ' + paths[2] })
  expect(panel.querySelector('pre')?.textContent).toBe(text)
  expect(panel.textContent).toContain('首尾可能是行内片段')
})

it.each(['duplicate', 'total', 'unexpected'])(
  'does not authorize a %s window response',
  async (scenario) => {
    const { user, begin, submissions } = mount({
      preview: async (input) => {
        const original: ContextPreview = await (await previewWithPins(input)).json()
        return Response.json({
          ...original,
          limits: { ...baseline.limits, characters: scenario === 'total' ? 40 : 26000 },
          pinned_windows:
            scenario === 'duplicate'
              ? [windowFor(paths[2]), windowFor(paths[2])]
              : scenario === 'unexpected'
                ? [windowFor(paths[2])]
                : original.pinned_windows,
        })
      },
    })
    await begin()
    if (scenario !== 'unexpected') {
      await user.click(button('调整外发范围'))
      await user.click(pin(paths[2]))
      await user.click(pin(paths[0]))
    }
    await user.click(button('预览外发内容'))
    await screen.findByText(/预览与所选快照/)
    expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
    expect(submissions()).toHaveLength(0)
  },
)

it('does not gate previews or clear an existing authorization on quota exhaustion and 429', async () => {
  const { user, begin, submissions } = mount({ status: 429 })
  await begin()
  await screen.findByText('今日额度已用尽')
  await user.click(button('预览外发内容'))
  const permission = await consent()
  await user.click(permission)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect((permission as HTMLInputElement).checked).toBe(true)
  expect(button('提交远程任务').hasAttribute('disabled')).toBe(false)
  await user.click(button('提交远程任务'))
  await screen.findByText('请求未确认')
  expect(submissions()).toHaveLength(2)
  expect(submissions()[1].headers.get('Idempotency-Key')).toBe(
    submissions()[0].headers.get('Idempotency-Key'),
  )
})
it('blocks empty scopes and restores a clean demo payload when leaving remote mode', async () => {
  const { user, begin, submissions } = mount()
  await begin()
  await user.click(button('调整外发范围'))
  for (const directory of ['shop/', 'shopper/', 'tests/'])
    await user.click(check('排除目录 ' + directory))
  expect(button('预览外发内容').hasAttribute('disabled')).toBe(true)
  await user.click(button('清空排除'))
  await user.click(button('预览外发内容'))
  await user.click(await consent())
  await user.click(button('示例回放'))
  await user.click(button('开始回放'))
  await screen.findByText('请求未确认')
  expect(submissions()[0].body).toEqual({ repo_id: repo.id, mode: 'demo', prompt: example })
})
