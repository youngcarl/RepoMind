import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import { cleanup, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient } from '@tanstack/react-query'
import { App } from './App'
import { quotaFixture } from './quota-fixture'
import { recordTask, TaskDiagnosis } from './TaskLifecycle'
import { type Task, type Session } from './api'

const at = '2026-02-01T01:00:00Z'
const parent: Task = {
  id: 'parent',
  repo_id: 'repo',
  prompt: '测试订单金额的边界规则',
  requested_by: 'Alex',
  created_at: at,
  updated_at: at,
  mode: 'demo',
  status: 'queued',
  summary: '',
  model: null,
  checks: [],
  diff: '',
  refs: [],
  plan: [],
  review: null,
  error: null,
  usage: { input_tokens: 0, output_tokens: 0, calls: 0 },
}
const stopped: Task = {
  ...parent,
  status: 'cancelled',
  diagnosis: { title: '主动取消', code: 'user_cancelled', action: '核对范围后重试。' },
}
const failed: Task = {
  ...parent,
  status: 'failed',
  error: 'API 未响应',
  diagnosis: { title: '模型连接超时', code: 'timeout', action: '检查模型配置并重试。' },
}
const child: Task = {
  ...parent,
  id: 'child',
  created_at: '2026-02-01T01:01:00Z',
  retry_of: 'parent',
  status: 'pending_review',
}
const defaultSession: Session = {
  actor: 'Alex',
  workspace: 'Studio',
  role: 'developer',
  demo: true,
  remote_enabled: true,
  verification_enabled: false,
  model: 'updated-model',
}
const button = (name: string) => screen.getByRole('button', { name })
const waitButton = (name: string) => screen.findByRole('button', { name })
const json = (data: unknown, status = 200) => Response.json(data, { status })

function mount(
  initial: Task,
  session: Partial<Session> = {},
  behavior: 'ok' | 'cancel-race' | 'unknown' | 'prior-retry' = 'ok',
  eventKind = 'step',
) {
  let current = initial
  let retried = false
  const calls: { url: string; body?: unknown; headers: Headers; signal?: AbortSignal | null }[] = []
  const posts = () => calls.filter((c) => c.body)
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : undefined
    calls.push({ url, body, headers: new Headers(init.headers), signal: init.signal })
    if (url === '/api/session') return json({ ...defaultSession, ...session })
    if (url === '/api/quota')
      return Response.json(
        posts().length ? { ...quotaFixture, used: 10, remaining: 0, exhausted: true } : quotaFixture,
      )
    if (url === '/api/repos')
      return json([
        { id: 'repo', name: 'shop', revision: '123abc', sample: true, files: [], edges: [], symbols: 0 },
      ])
    if (url === '/api/tasks') return json(retried ? [child, current] : [current])
    if (url === '/api/tasks/parent') return json(current)
    if (url === '/api/tasks/child') return json(child)
    if (url.endsWith('/events'))
      return json([{ seq: 1, kind: eventKind, message: '处理步骤', paths: [], at }])
    if (url.includes('/stream?'))
      return new Response(
        new ReadableStream({
          start(controller) {
            init.signal?.addEventListener('abort', () => controller.close(), { once: true })
          },
        }),
        { headers: { 'Content-Type': 'text/event-stream' } },
      )
    if (url === '/api/tasks/parent/cancel') {
      if (behavior === 'cancel-race') {
        current = { ...current, status: 'pending_review', updated_at: '2026-02-01T01:01:00Z' }
        return json({ detail: '任务已完成，请刷新。' }, 409)
      }
      current = { ...stopped, error: body.reason }
      return json(current)
    }
    if (url === '/api/tasks/parent/retry') {
      if (behavior === 'unknown' && posts().length === 1) return json({ detail: '请求结果未知' }, 503)
      retried = true
      current = { ...current, retry_id: child.id }
      if (behavior === 'prior-retry') return json({ detail: '已在另一页面重试。' }, 409)
      return json(child, 202)
    }
    throw Error(url)
  })
  vi.stubGlobal('fetch', fetch)
  render(<App />)
  return { user: userEvent.setup(), calls, posts }
}
beforeEach(() => {
  window.history.replaceState(null, '', '/#repo=repo&page=task&task=parent')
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
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('confirms cancellation with a trimmed optional reason and aborts the active stream', async () => {
  const { user, calls, posts } = mount({ ...parent, status: 'running', mode: 'remote' })
  await waitFor(() => expect(calls.some((c) => c.url.includes('/stream?'))).toBe(true))
  const active = calls.find((c) => c.url.includes('/stream?'))!.signal
  await user.click(button('取消任务'))
  const dialog = within(screen.getByRole('dialog', { name: '取消任务' }))
  expect(dialog.getByText(/远程请求仍可能产生费用/)).toBeTruthy()
  const reason = dialog.getByRole('textbox', { name: '取消原因' })
  expect(reason.getAttribute('maxlength')).toEqual('240')
  await user.type(reason, '  变更范围调整  ')
  expect(posts()).toHaveLength(0)
  await user.click(dialog.getByRole('button', { name: '确认取消' }))
  await screen.findByText('已取消')
  await screen.findByText('变更范围调整')
  expect(screen.getByRole('region', { name: '任务诊断' })).toBeTruthy()
  expect(posts()).toHaveLength(1)
  expect(posts()[0].body).toEqual({ reason: '变更范围调整' })
  expect(active?.aborted).toBe(true)
  expect(calls.filter((c) => c.url.includes('/stream?'))).toHaveLength(1)
  expect(screen.queryByRole('button', { name: '取消任务' })).toBeNull()
})
it('leaves queued work intact on dismissal; empty reasons are supported', async () => {
  const { user, posts } = mount(parent)
  await user.click(await waitButton('取消任务'))
  expect(screen.getByText(/示例回放不调用远程模型/)).toBeTruthy()
  await user.click(button('继续执行'))
  expect(posts()).toHaveLength(0)
  await user.click(button('取消任务'))
  await user.click(button('确认取消'))
  await waitButton('重试任务')
  expect(posts()[0].body).toEqual({ reason: '' })
})
it.each([
  { status: 'running', actor: 'Taylor', role: 'developer' },
  { status: 'failed', actor: 'Alex', role: 'reviewer' },
  { status: 'cancelled', actor: 'Taylor', role: 'developer' },
] as const)('respects owner and role for $status ($role/$actor)', async ({ status, actor, role }) => {
  const current = status === 'running' ? { ...parent, status } : status === 'failed' ? failed : stopped
  const { posts } = mount(current, { actor, role })
  await screen.findByRole('heading', { level: 1, name: parent.prompt })
  if (current.diagnosis) expect(screen.getByText(current.diagnosis.action)).toBeTruthy()
  expect(screen.queryByRole('button', { name: '取消任务' })).toBeNull()
  expect(screen.queryByRole('button', { name: '重试任务' })).toBeNull()
  expect(posts()).toHaveLength(0)
})
it('opens a single linked retry and lets both generations navigate the lineage', async () => {
  const { user, posts } = mount(stopped)
  await user.click(await waitButton('重试任务'))
  expect(screen.queryByRole('checkbox')).toBeNull()
  await user.click(button('确认重试'))
  await user.click(await waitButton('查看原任务'))
  await waitButton('查看重试任务')
  expect(window.location.hash).toContain('task=parent')
  expect(screen.queryByRole('button', { name: '重试任务' })).toBeNull()
  await user.click(button('查看重试任务'))
  await waitButton('查看原任务')
  expect(window.location.hash).toContain('task=child')
  expect(posts()).toHaveLength(1)
  expect(posts()[0].body).toEqual({ confirm_remote: false })
  expect(posts()[0].headers.get('Idempotency-Key')).toBeTruthy()
})
it('requires explicit consent again for the pinned remote model and reuses the attempt key on uncertainty', async () => {
  const { user, posts } = mount(
    { ...failed, mode: 'remote', model: 'original-model' },
    { demo: false },
    'unknown',
  )
  await user.click(await waitButton('重试任务'))
  expect(button('确认重试').hasAttribute('disabled')).toBe(true)
  expect(within(screen.getByRole('dialog')).getByText('original-model')).toBeTruthy()
  await user.click(screen.getByRole('checkbox', { name: '确认远程重试' }))
  await user.click(button('确认重试'))
  await screen.findByText('请求结果未知')
  await screen.findByText('今日额度已用尽')
  expect(posts()).toHaveLength(1)
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回任务' }))
  await user.click(button('重试任务'))
  expect(button('确认重试').hasAttribute('disabled')).toBe(true)
  await user.click(screen.getByRole('checkbox', { name: '确认远程重试' }))
  await user.click(button('确认重试'))
  await waitButton('查看原任务')
  expect(posts()).toHaveLength(2)
  expect(posts()[1].body).toEqual({ confirm_remote: true })
  const key = posts()[0].headers.get('Idempotency-Key')
  expect(key).toBeTruthy()
  expect(posts()[1].headers.get('Idempotency-Key')).toBe(key)
})
it('blocks remote retries when the provider is disabled', async () => {
  const { user, posts } = mount({ ...failed, mode: 'remote' }, { remote_enabled: false })
  await user.click(await waitButton('重试任务'))
  expect(button('确认重试').hasAttribute('disabled')).toBe(true)
  expect(posts()).toHaveLength(0)
})
it.each(['cancel-race', 'prior-retry'] as const)(
  'refreshes detail, list, and the lifecycle action after a 409: %s',
  async (behavior) => {
    const cancel = behavior === 'cancel-race'
    const { user, calls, posts } = mount(cancel ? parent : failed, {}, behavior)
    await user.click(await waitButton(cancel ? '取消任务' : '重试任务'))
    await user.click(button(cancel ? '确认取消' : '确认重试'))
    await screen.findByText(/任务状态已变化/)
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '返回任务' }))
    await waitButton(cancel ? '评审变更' : '查看重试任务')
    expect(calls.filter((c) => c.url === '/api/tasks').length).toBeGreaterThan(1)
    expect(calls.some((c) => c.url === '/api/tasks/parent')).toBe(true)
    expect(posts()).toHaveLength(1)
  },
)
const provider: Task = {
  ...failed,
  mode: 'remote',
  model: 'test-model',
  error: 'RAW-FIXTURE-DO-NOT-RENDER',
  diagnosis: {
    code: 'provider_truncated',
    title: '输出被截断',
    action: '缩小修改范围。',
    stage: 'repair',
  },
  usage: { calls: 3, reported_calls: 2, input_tokens: 715, output_tokens: 61 },
  checks: [{ name: 'Python 语法', status: 'failed', detail: 'earlier syntax diagnostic' }],
}

const repairBudget = {
  characters: 49000,
  limit: 48000,
  over_by: 1000,
  source_json: 44900,
  repair_extra: 4000,
}
const blockedDiagnosis: NonNullable<Task['diagnosis']> = {
  code: 'context_budget',
  stage: 'repair',
  title: '修正请求在发送前超限',
  action: '请新建任务，调整外发范围后重新预览并试算编辑预算。',
  budget: repairBudget,
}
const blockedTask: Task = {
  ...provider,
  context_digest: 'bound',
  usage: { calls: 2, reported_calls: 2, input_tokens: 144, output_tokens: 10 },
  diagnosis: blockedDiagnosis,
}
it('labels a blocked repair before sending and preserves consent and the existing retry request', async () => {
  const { user, posts } = mount(blockedTask, { demo: false }, 'ok', 'verification')
  const section = within(await screen.findByRole('region', { name: '任务诊断' }))
  const facts = within(section.getByRole('group', { name: '发送前拦截' }))
  expect(facts.getByText('修正阶段 · 发送前拦截')).toBeTruthy()
  expect(facts.getByText('业务 JSON 49,000 / 48,000 字符')).toBeTruthy()
  expect(facts.getByText('超出 1,000 字符')).toBeTruthy()
  expect(facts.getByText('源码 JSON 44,900 字符')).toBeTruthy()
  expect(facts.getByText('修正附加 4,000 字符')).toBeTruthy()
  expect(section.getByText(/本步未发出请求，未登记额度/)).toBeTruthy()
  expect(section.getByText(/此前步骤可能已有用量，字符数不能直接换算为 Token/)).toBeTruthy()
  expect(section.getByText(blockedDiagnosis.action)).toBeTruthy()
  expect(screen.queryByText(provider.error!)).toBeNull()
  const event = await screen.findByText('verification')
  expect(event.closest('li')?.textContent).toContain('修正前检查')
  expect(screen.getByRole('heading', { name: '修正前检查' })).toBeTruthy()
  await user.click(button('重试任务'))
  const dialog = within(screen.getByRole('dialog', { name: '重试任务' }))
  expect(dialog.getByRole('note').textContent).toContain('重试沿用原外发范围，仍可能超限')
  expect(button('确认重试').hasAttribute('disabled')).toBe(true)
  expect(posts()).toHaveLength(0)
  await user.click(dialog.getByRole('checkbox', { name: '确认远程重试' }))
  await user.click(button('确认重试'))
  await waitFor(() => expect(posts()).toHaveLength(1))
  expect(posts()[0].body).toEqual({ confirm_remote: true })
  expect(posts()[0].url).toBe('/api/tasks/parent/retry')
})

it('separates an explicit first edit stop from a repair even at the single-character boundary', () => {
  const current: Task = {
    ...blockedTask,
    usage: { ...parent.usage, calls: 1 },
    diagnosis: {
      ...blockedDiagnosis,
      title: '首次编辑请求在发送前超限',
      stage: 'edit',
      budget: { ...repairBudget, characters: 48001, over_by: 1, repair_extra: 0 },
    },
  }
  const { rerender } = render(<TaskDiagnosis task={current} />)
  const facts = within(screen.getByRole('group', { name: '发送前拦截' }))
  expect(facts.getByText('编辑阶段 · 发送前拦截')).toBeTruthy()
  expect(facts.getByText('超出 1 字符')).toBeTruthy()
  expect(facts.queryByText(/修正附加/)).toBeNull()
  rerender(
    <TaskDiagnosis
      task={{
        ...blockedTask,
        diagnosis: { ...blockedDiagnosis, budget: { ...repairBudget, repair_extra: 1000 } },
      }}
    />,
  )
  expect(screen.getByText('修正阶段 · 发送前拦截')).toBeTruthy()
})

it.each([
  { limit: 48001 },
  { characters: 48000, over_by: 0 },
  { characters: 1048577, over_by: 1000577 },
  { characters: 49000.5, over_by: 1000.5 },
  { over_by: 999 },
  { source_json: 1 },
  { source_json: 45000 },
  { source_json: 320.5 },
  { repair_extra: 0 },
  { repair_extra: 999 },
  { repair_extra: -1 },
  { repair_extra: 1000.5 },
])('keeps neutral failure details for inconsistent budget metadata %j', (change) => {
  render(
    <TaskDiagnosis
      task={{
        ...blockedTask,
        diagnosis: { ...blockedDiagnosis, budget: { ...repairBudget, ...change } },
      }}
    />,
  )
  expect(screen.getByText('context_budget')).toBeTruthy()
  expect(screen.queryByRole('group', { name: '发送前拦截' })).toBeNull()
  expect(screen.queryByText(/未登记额度/)).toBeNull()
})

it('never infers a budget stop from legacy or unrelated records', () => {
  const { rerender } = render(<TaskDiagnosis task={blockedTask} />)
  const variants: Partial<Task>[] = [
    { diagnosis: { ...blockedDiagnosis, budget: null } },
    { diagnosis: { ...blockedDiagnosis, budget: undefined } },
    { diagnosis: { ...blockedDiagnosis, stage: undefined } },
    { diagnosis: { ...blockedDiagnosis, stage: 'planning' } },
    { diagnosis: { ...blockedDiagnosis, stage: 'edit' }, usage: { ...parent.usage, calls: 1 } },
    { diagnosis: { ...blockedDiagnosis, code: 'timeout' } },
    { usage: { ...parent.usage, calls: 1 } },
    { mode: 'demo' },
    { status: 'cancelled' },
    { status: 'running' },
    { diff: 'stored patch' },
  ]
  for (const change of variants) {
    rerender(<TaskDiagnosis task={{ ...blockedTask, ...change }} />)
    expect(screen.queryByRole('group', { name: '发送前拦截' })).toBeNull()
  }
})

it('keeps the final repair stop distinct from verification on the earlier proposal', async () => {
  const { calls, user } = mount(provider, { demo: false }, 'ok', 'verification')
  const fault = within(await screen.findByRole('region', { name: '任务诊断' }))
  expect(fault.getByText('修正阶段终止')).toBeTruthy()
  expect(fault.getByText('未生成可评审补丁')).toBeTruthy()
  expect(fault.getByText('provider_truncated')).toBeTruthy()
  expect(fault.getByText('缩小修改范围。')).toBeTruthy()
  expect(fault.getByRole('group', { name: '调用记录' }).textContent).toContain(
    '已登记 3 次请求，完整回报 2/3',
  )
  expect(fault.getByText(/登记不代表请求已送达/)).toBeTruthy()
  expect(screen.queryByText(provider.error!)).toBeNull()
  const event = await screen.findByText('verification')
  expect(event.closest('li')?.textContent).toContain('修正前检查')
  expect(screen.getByRole('heading', { name: '修正前检查' })).toBeTruthy()
  expect(screen.getByText(/并非本次修正的验证结果/)).toBeTruthy()
  expect(screen.getByText('输入 715 tokens')).toBeTruthy()
  expect(screen.getByText('输出 61 tokens')).toBeTruthy()
  expect(screen.getByText('仅汇总完整回报的调用')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '评审变更' })).toBeNull()
  expect(screen.queryByRole('button', { name: '下载补丁' })).toBeNull()
  expect(screen.getByRole('button', { name: '重试任务' })).toBeTruthy()
  await user.click(button('执行计划'))
  expect(fault.getByText('已回报用量 · 输入 715 / 输出 61 tokens')).toBeTruthy()
  expect(calls.filter((c) => c.url.includes('/tasks/parent/')).map((c) => c.url)).toEqual([
    '/api/tasks/parent/events',
  ])
})

it.each([
  ['provider_refused', 'planning', '规划阶段终止'],
  ['provider_tool', 'edit', '编辑阶段终止'],
  ['provider_protocol', undefined, '终止阶段未记录'],
] as const)(
  'uses only explicit stage metadata for %s, never a request count',
  async (code, stage, label) => {
    const current: Task = {
      ...provider,
      diagnosis: { code, stage, title: '模型响应异常', action: '检查请求。' },
      usage: { calls: 3, reported_calls: 0, input_tokens: 0, output_tokens: 0 },
      checks: [],
    }
    const { user } = mount(current, { demo: false, role: 'reviewer' })
    const result = within(await screen.findByRole('region', { name: '任务诊断' }))
    expect(result.getByText(label)).toBeTruthy()
    expect(result.getByText(code)).toBeTruthy()
    expect(result.getByText('已登记 3 次请求，完整回报 0/3')).toBeTruthy()
    expect(screen.getByText('用量未知')).toBeTruthy()
    expect(screen.queryByText('修正前检查')).toBeNull()
    expect(screen.queryByText(/输入 0/)).toBeNull()
    expect(screen.queryByRole('button', { name: '重试任务' })).toBeNull()
    await user.click(button('代码变更'))
    expect(result.getByText('用量未知')).toBeTruthy()
  },
)

it('preserves legacy usage as unknown and does not invent checks or a missing patch', () => {
  const current = {
    ...provider,
    diff: 'stored draft',
    checks: [],
    usage: { calls: 3, input_tokens: 0, output_tokens: 0 },
  }
  const { rerender } = render(<TaskDiagnosis task={current} />)
  expect(screen.getByText('用量未知')).toBeTruthy()
  expect(screen.queryByText(/完整回报/)).toBeNull()
  expect(screen.queryByText('未生成可评审补丁')).toBeNull()
  expect(screen.queryByText('修正前检查')).toBeNull()
  rerender(
    <TaskDiagnosis
      task={{ ...current, usage: { calls: 3, reported_calls: 3, input_tokens: 33, output_tokens: 0 } }}
    />,
  )
  expect(screen.getByText('已回报用量 · 输入 33 / 输出 0 tokens')).toBeTruthy()
  rerender(<TaskDiagnosis task={failed} />)
  expect(screen.queryByRole('group', { name: '调用记录' })).toBeNull()
  expect(screen.getByText(failed.error!)).toBeTruthy()
})

it('fences stale GETs before persisting a cancellation to both caches', async () => {
  const client = new QueryClient()
  const key = ['task', parent.repo_id, parent.id]
  client.setQueryData(key, parent)
  client.setQueryData(['tasks'], [parent])
  let complete!: (task: Task) => void
  const active = client
    .fetchQuery({
      queryKey: key,
      queryFn: () =>
        new Promise<Task>((resolve) => {
          complete = resolve
        }),
    })
    .catch(() => null)
  recordTask(client, stopped)
  complete(parent)
  await active
  expect(client.getQueryData(key)).toEqual(stopped)
  expect(client.getQueryData(['tasks'])).toEqual([stopped])
  client.clear()
})
