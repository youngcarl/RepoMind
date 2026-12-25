import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import { quotaFixture } from './quota-fixture'
import { createApi, type Insights, type Repo, type Task } from './api'

const at = '2026-01-01T00:00:00Z'
const repos: Repo[] = ['alpha', 'beta'].map((id) => ({
  id,
  name: 'shop-' + id,
  revision: '12345678',
  sample: false,
  created_at: at,
  files: [],
  symbols: 0,
  edges: [],
}))
const task: Task = {
  id: 'e15d86a7ac42',
  repo_id: 'beta',
  prompt: '修复历史订单精度',
  status: 'failed',
  mode: 'remote',
  created_at: at,
  updated_at: at,
  requested_by: 'Dev',
  summary: '',
  plan: [],
  refs: [],
  diff: '',
  checks: [],
  error: '解析失败',
  review: null,
  model: 'test-service',
  usage: { calls: 3, input_tokens: 0, output_tokens: 0 },
  diagnosis: { code: 'invalid_response', title: '返回格式错误', action: '检查输出格式' },
}
const noLatency = { count: 0, p50_ms: null, p95_ms: null }
function sample(params: URLSearchParams): Insights {
  const mode = params.get('mode') === 'demo' ? 'demo' : 'remote'
  const days = Number(params.get('days')) as Insights['days']
  const count = days === 1 ? 24 : days
  const time = (i: number) =>
    new Date(Date.parse(at) + i * (days === 1 ? 3600000 : 86400000)).toISOString()
  return {
    days,
    mode,
    scope: params.has('repo_id') ? 'repository' : 'workspace',
    window_start: time(0),
    window_end: time(count),
    truncated: false,
    limit: 2000,
    total: 6,
    statuses: {
      pending_review: 1,
      approved: 1,
      rejected: 1,
      failed: 1,
      running: 0,
      queued: 1,
      cancelled: 1,
    },
    retries: 1,
    repairs: 2,
    recovered: 1,
    usage:
      mode === 'demo'
        ? { calls: 0, reported_calls: 0, input_tokens: 0, output_tokens: 0 }
        : { calls: 9, reported_calls: 7, input_tokens: 1_232, output_tokens: 800 },
    latency: {
      queue: { count: 4, p50_ms: 1, p95_ms: 864 },
      execution: { count: 4, p50_ms: 1000, p95_ms: 125000 },
      model: noLatency,
      verification: noLatency,
      review: { count: 2, p50_ms: 0, p95_ms: 3600000 },
    },
    trend: Array.from({ length: count }, (_, i) => ({
      start: time(i),
      total: i === 0 ? 4 : i === 1 ? 2 : 0,
      failed: i === 0 ? 1 : 0,
      ready: i === 0 ? 2 : i === 1 ? 1 : 0,
    })),
    diagnoses: [{ code: 'invalid_response', title: '返回格式错误', count: 1 }],
    failures: [
      {
        task_id: task.id,
        repo_id: 'beta',
        code: 'invalid_response',
        title: '返回格式错误',
        created_at: at,
      },
    ],
  }
}
function mount({
  hash = '#page=insights&repo=alpha',
  demo = false,
  empty = false,
  overrides = {},
  usage = task.usage,
}: {
  hash?: string
  demo?: boolean
  empty?: boolean
  overrides?: Partial<Insights>
  usage?: Task['usage']
} = {}) {
  const calls: string[] = []
  window.history.replaceState(null, '', '/' + hash)
  const user = userEvent.setup()
  vi.stubGlobal('fetch', async (path: string) => {
    calls.push(path)
    if (path === '/api/session')
      return Response.json({
        workspace: 'Example',
        actor: 'Dev',
        role: 'developer',
        demo,
        remote_enabled: !demo,
        model: null,
        verification_enabled: false,
      })
    if (path === '/api/quota') return Response.json(quotaFixture)
    if (path === '/api/repos') return Response.json(empty ? [] : repos)
    if (path === '/api/tasks') return Response.json([])
    if (path === '/api/tasks/' + task.id) return Response.json({ ...task, usage })
    if (path === '/api/tasks/' + task.id + '/events') return Response.json([])
    if (path.startsWith('/api/insights?')) {
      const params = new URL(path, window.location.origin).searchParams
      return Response.json({ ...sample(params), ...overrides })
    }
    return Response.json({ detail: 'unexpected ' + path }, { status: 400 })
  })
  render(<App />)
  return { user, queries: () => calls.filter((path) => path.startsWith('/api/insights?')) }
}
const button = (name: string) => screen.getByRole('button', { name })
const region = (name: string) => screen.getByRole('region', { name })
beforeEach(() => {
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('opens workspace insights in demo mode, switches window, repository and task mode, then refreshes the selected query', async () => {
  const { user, queries } = mount({ hash: '', demo: true })
  await user.click(await screen.findByRole('button', { name: '运行观测' }))
  await screen.findByText(/示例回放不调用远程模型/)
  expect(queries()).toEqual(['/api/insights?days=7&mode=demo'])
  expect(button('当前工作区').getAttribute('aria-pressed')).toBe('true')
  await user.click(button('24 小时'))
  const hourly = await screen.findByRole('group', { name: '每小时任务量' })
  expect(within(hourly).getAllByRole('button')).toHaveLength(24)
  await user.click(button('仅当前仓库'))
  await waitFor(() => expect(queries().at(-1)).toBe('/api/insights?days=1&mode=demo&repo_id=alpha'))
  await user.click(button('远程任务'))
  await screen.findByText('1,232')
  await user.click(button('30 天'))
  const daily = await screen.findByRole('group', { name: '每日任务量' })
  expect(within(daily).getAllByRole('button')).toHaveLength(30)
  expect(location.hash).toContain('scope=repository')
  expect(queries().at(-1)).toBe('/api/insights?days=30&mode=remote&repo_id=alpha')
  const n = queries().length
  await user.click(button('刷新观测'))
  await waitFor(() => expect(queries()).toHaveLength(n + 1))
  expect(queries().at(-1)).toBe(queries().at(-2))
})
it('shows the truncation boundary, buckets by creation time, and distinguishes no sample from zero duration', async () => {
  const { user, queries } = mount({ overrides: { truncated: true, limit: 6 } })
  await screen.findByText(/仅统计最新 6 条任务/)
  expect(queries()).toEqual(['/api/insights?days=7&mode=remote'])
  expect(screen.getByText(/按创建时间统计/)).toBeTruthy()
  expect(screen.getByText('其中 1 个进入评审')).toBeTruthy()
  const stages = within(region('阶段耗时'))
  expect(stages.getAllByText('—')).toHaveLength(4)
  for (const text of ['1 ms', '1 s', '2.08 min', '0 ms', '1 h'])
    expect(stages.getByText(text)).toBeTruthy()
  const points = within(region('任务趋势')).getAllByRole('button')
  expect(points).toHaveLength(7)
  expect(points[1].getAttribute('aria-pressed')).toBe('true')
  await user.click(points[0])
  expect(points[0].getAttribute('aria-pressed')).toBe('true')
  expect(screen.getByText('01-01 00:00 UTC 起')).toBeTruthy()
  expect(points.filter((p) => p.tabIndex === 0)).toEqual([points[0]])
  await user.keyboard('{ArrowRight}')
  expect(document.activeElement).toBe(points[1])
  await user.keyboard('{End}')
  expect(document.activeElement).toBe(points[6])
  expect(region('状态分布').querySelectorAll('dt')).toHaveLength(7)
  expect(within(region('失败诊断')).getByText('invalid_response')).toBeTruthy()
})
it('keeps workspace access without any repository and renders an honest empty state', async () => {
  const { queries } = mount({ empty: true, demo: true, hash: '#page=insights', overrides: { total: 0 } })
  await screen.findByRole('heading', { name: '暂无样本' })
  expect(queries()).toEqual(['/api/insights?days=7&mode=demo'])
  expect(button('仅当前仓库').hasAttribute('disabled')).toBe(true)
  expect(screen.queryByRole('region', { name: '任务趋势' })).toBeNull()
})
it('does not silently substitute a different repository for an unavailable pinned repository', async () => {
  const { user, queries } = mount({
    hash: '#page=insights&scope=repository&repo=missing&days=5&mode=other',
  })
  await screen.findByText(/此仓库不可用/)
  expect(queries()).toHaveLength(0)
  expect(button('导出观测报告').hasAttribute('disabled')).toBe(true)
  await user.click(button('当前工作区'))
  await screen.findByRole('region', { name: '任务趋势' })
  expect(queries()).toEqual(['/api/insights?days=7&mode=remote'])
})
it('distinguishes registered calls from complete reports and never invents token totals for missing reports', async () => {
  mount({ overrides: { usage: { calls: 3, reported_calls: 0, input_tokens: 0, output_tokens: 0 } } })
  const stats = within(await screen.findByRole('region', { name: '调用与用量' }))
  expect(stats.getByText('0 / 3')).toBeTruthy()
  expect(stats.getAllByText('—')).toHaveLength(2)
  expect(stats.getByText(/不代表免费/)).toBeTruthy()
})
it('opens an older failure in a different repository and labels legacy remote usage as unknown', async () => {
  const { user } = mount()
  const rows = within(await screen.findByRole('region', { name: '近期失败任务' }))
  expect(rows.getByText('shop-beta')).toBeTruthy()
  expect(rows.getByText('invalid_response')).toBeTruthy()
  await user.click(rows.getByRole('button', { name: '查看失败任务 #e15d86a7' }))
  await screen.findByRole('heading', { name: task.prompt })
  expect(location.hash).toContain('repo=beta')
  expect(location.hash).toContain('task=' + task.id)
  expect(await screen.findByText('用量未知')).toBeTruthy()
  expect(screen.queryByText('输入 0 tokens')).toBeNull()
})
it('shows report coverage alongside partially reported tokens in a remote task timeline', async () => {
  const { user } = mount({
    usage: { calls: 3, reported_calls: 2, input_tokens: 340, output_tokens: 23 },
  })
  await user.click(await screen.findByRole('button', { name: '查看失败任务 #e15d86a7' }))
  await screen.findByText('完整回报 2/3')
  expect(screen.getByText('输入 340 tokens')).toBeTruthy()
  expect(screen.getByText('仅汇总完整回报的调用')).toBeTruthy()
})
it('exports authenticated HTML for the selected filters and rejects a JSON error masquerading as a report', async () => {
  const links: string[] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    links.push(this.download)
  })
  const original = URL.createObjectURL
  Object.defineProperty(URL, 'createObjectURL', { value: () => 'blob:report', configurable: true })
  const request = vi.fn(async (_url: string, _opts: RequestInit) =>
    Response.json({ detail: 'not a report' }),
  )
  request.mockResolvedValueOnce(
    new Response('<html lang="zh"></html>', { headers: { 'Content-Type': 'text/html; charset=utf-8' } }),
  )
  vi.stubGlobal('fetch', request)
  const api = createApi({ key: 'test-only' }, () => {})
  try {
    await api.exportInsights({ mode: 'remote', days: 30, repo_id: 'alpha+beta & 1' })
    const [url, opts] = request.mock.calls[0]
    expect(url).toBe('/api/insights/report?days=30&mode=remote&repo_id=alpha%2Bbeta+%26+1')
    expect(new Headers(opts.headers).get('Authorization')).toBe('Bearer test-only')
    await expect(api.exportInsights({ mode: 'demo', days: 1 })).rejects.toThrow(/文件响应异常/)
    expect(links).toEqual(['repomind-insights-remote-30d.html'])
  } finally {
    Object.defineProperty(URL, 'createObjectURL', { value: original, configurable: true })
  }
})
