import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { App } from './App'
import type { ModelSettings, Repo, Session } from './api'

const providers: ModelSettings['providers'] = [
  { id: 'openai', label: 'OpenAI', base_url: 'https://openai.example/v1' },
  { id: 'deepseek', label: 'DeepSeek', base_url: 'https://deepseek.example' },
  { id: 'openrouter', label: 'OpenRouter', base_url: 'https://openrouter.example/api/v1' },
]
const repo: Repo = {
  id: 'snapshot',
  name: 'orbit-shop',
  revision: '12345678',
  sample: true,
  created_at: '2026-01-01T00:00:00Z',
  files: [{ path: 'price.py', language: 'Python', lines: 1 }],
  symbols: 1,
  edges: [],
}
const key = 'fixture-key-only'
const localPath = '/api/local-model'
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement
const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement
const fill = (label: string, value: string) => fireEvent.change(field(label), { target: { value } })
const saved = { provider: 'deepseek' as const, model: 'fixture-chat', enabled: true }
const proto = HTMLDialogElement.prototype
const { showModal, close } = proto

beforeEach(() => {
  window.history.replaceState(null, '', '/#repo=snapshot&page=tasks')
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { value: vi.fn(), configurable: true })
  proto.showModal = function () {
    this.open = true
  }
  proto.close = function () {
    this.open = false
  }
})
afterEach(() => {
  cleanup()
  proto.showModal = showModal
  proto.close = close
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function mount(
  options: {
    enabled?: boolean
    session?: Partial<Session>
    respond?: (action: string, signal?: AbortSignal | null) => Response | Promise<Response> | undefined
  } = {},
) {
  const initial: ModelSettings = {
    providers,
    provider: 'openai',
    model: '',
    enabled: false,
    revision: 'v1',
  }
  let state = options.enabled ? { ...initial, ...saved } : initial
  const posts: { path: string; init: RequestInit; body: Record<string, unknown> }[] = []
  const calls: string[] = []
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    calls.push(path)
    if (path === '/api/session')
      return Response.json({
        workspace: 'Local',
        actor: 'Alex',
        role: 'developer',
        demo: true,
        local_models: true,
        remote_enabled: state.enabled,
        model: state.model || null,
        verification_enabled: false,
        ...options.session,
      })
    if (path === '/api/repos') return Response.json([repo])
    if (path === '/api/tasks' && !init.method) return Response.json([])
    if (path === localPath) return Response.json(state)
    if (init.method !== 'POST') throw Error('unexpected read')
    const body = JSON.parse(String(init.body))
    posts.push({ path, init, body })
    if (path === '/api/context/preview')
      return Response.json({
        model: state.model,
        provider: state.provider,
        digest: 'checked-context',
        revision: repo.revision,
        file_count: 1,
        excluded_paths: [],
        candidate_tests: [],
        import_edges: [],
        inventory: ['price.py'],
        evidence: [{ path: 'price.py', start: 1, end: 1, symbol: 'price', snippet: 'return 0' }],
        limits: { files: 6, characters: 26000, per_file: 11000 },
      })
    if (path === '/api/tasks') return Response.json({ detail: '范围已变更' }, { status: 409 })
    const action = path.slice(localPath.length + 1)
    const intercept = options.respond?.(action, init.signal)
    if (intercept) return intercept
    if (action === 'models')
      return Response.json({
        models: ['vendor/chat:free', 'bad id', 'vendor/chat:free', key, 'fixture-chat'],
      })
    if (action === 'test') return Response.json({ ok: true })
    if (action === 'enable')
      state = { providers, revision: 'v2', enabled: true, provider: body.provider, model: body.model }
    else if (action === 'clear') state = { ...initial, revision: 'v3' }
    else throw Error('unexpected write')
    return Response.json(state)
  })
  render(<App />)
  const user = userEvent.setup()
  async function open() {
    const trigger = await screen.findByRole('button', { name: '模型设置' })
    trigger.focus()
    await user.keyboard('{Enter}')
    await screen.findByLabelText('API 密钥')
  }
  return { user, posts, calls, open }
}

it.each<Partial<Session>>([{ local_models: undefined }, { role: 'reviewer' }])(
  'keeps model settings out of ineligible sessions %j',
  async (session) => {
    const { user, calls } = mount({ session })
    await screen.findByRole('button', { name: '使用指南' })
    expect(screen.queryByRole('button', { name: '模型设置' })).toBeNull()
    if (!session.role) {
      await user.click(button('新建任务'))
      expect(screen.queryByRole('button', { name: '设置模型' })).toBeNull()
    }
    expect(calls.some((path) => path.startsWith(localPath))).toBe(false)
  },
)

it('enables a typed model in the composer without testing or sending code, then requires preview and consent', async () => {
  const { user, posts, calls } = mount()
  await user.click(await screen.findByRole('button', { name: '新建任务' }))
  expect(button('远程 Agent').disabled).toBe(true)
  await user.click(button('设置模型'))
  await screen.findByLabelText('服务商')
  await user.selectOptions(field('服务商'), 'deepseek')
  expect(screen.getByText(providers[1].base_url)).toBeTruthy()
  fill('API 密钥', key)
  fill('模型 ID', 'fixture-chat')
  expect(posts).toHaveLength(0)
  await user.click(button('启用模型'))
  await screen.findByLabelText('任务描述')
  expect(button('远程 Agent').getAttribute('aria-pressed')).toBe('true')
  expect(posts.map((p) => p.path)).toEqual([localPath + '/enable'])
  expect(posts[0].body).toEqual({
    provider: 'deepseek',
    revision: 'v1',
    api_key: key,
    model: 'fixture-chat',
  })
  await waitFor(() => expect(calls.filter((path) => path === '/api/session')).toHaveLength(2))
  const prompt = '为商品添加优惠规则'
  fill('任务描述', prompt)
  expect(button('提交远程任务').disabled).toBe(true)
  await user.click(button('预览外发内容'))
  const consent = await screen.findByRole('checkbox', { name: '同意远程外发' })
  expect(consent.closest('label')?.textContent).toContain('deepseek / fixture-chat')
  expect(button('提交远程任务').disabled).toBe(true)
  expect(posts).toHaveLength(2)
  await user.click(consent)
  await user.click(button('提交远程任务'))
  await screen.findByText('范围已变更')
  expect(posts[2].path).toBe('/api/tasks')
  expect(posts[2].body).toEqual({
    mode: 'remote',
    repo_id: repo.id,
    prompt,
    excluded_paths: [],
    context_digest: 'checked-context',
    confirm_remote: true,
  })
  expect(JSON.stringify(posts.slice(1))).not.toContain(key)
  expect(screen.queryByRole('checkbox', { name: '同意远程外发' })).toBeNull()
  expect(button('提交远程任务').disabled).toBe(true)
})

it('lists and tests only on explicit actions, resets drafts at provider boundaries and never persists secrets', async () => {
  const { user, posts, calls, open } = mount()
  await open()
  expect(field('API 密钥').type).toBe('password')
  expect(field('API 密钥').autocomplete).toBe('off')
  expect(button('获取模型列表').disabled).toBe(true)
  fill('API 密钥', key)
  field('API 密钥').focus()
  await user.keyboard('{Enter}')
  expect(posts).toHaveLength(0)
  await user.click(button('获取模型列表'))
  await screen.findByText('已获取 2 个模型。')
  expect(button('测试连接').disabled).toBe(true)
  await user.selectOptions(field('模型 ID'), 'vendor/chat:free')
  await user.click(button('测试连接'))
  await screen.findByText(/测试通过/)
  expect(posts.map((p) => p.path)).toEqual([localPath + '/models', localPath + '/test'])
  const access = { provider: 'openai', api_key: key, revision: 'v1' }
  expect(posts[0].body).toEqual(access)
  expect(posts[1].body).toEqual({ ...access, model: 'vendor/chat:free' })
  for (const { init } of posts) {
    expect(init.mode).toBe('same-origin')
    expect(init.redirect).toBe('error')
    expect(init.cache).toBe('no-store')
    const headers = new Headers(init.headers)
    expect(headers.get('X-RepoMind-Local')).toBe('1')
    expect(headers.get('Content-Type')).toBe('application/json')
    expect(headers.has('Authorization')).toBe(false)
  }
  for (const value of [
    document.body.innerHTML,
    location.href,
    ...calls,
    JSON.stringify(localStorage),
    JSON.stringify(sessionStorage),
  ])
    expect(value).not.toContain(key)
  await user.selectOptions(field('服务商'), 'openrouter')
  expect(field('API 密钥').value).toBe('')
  expect(field('模型 ID').value).toBe('')
  expect(screen.queryByText(/测试通过/)).toBeNull()
  expect(screen.queryByText('fixture-chat')).toBeNull()
  expect(button('获取模型列表').disabled).toBe(true)
  expect(button('启用模型').disabled).toBe(true)
  expect(posts).toHaveLength(2)
})

it('reuses only an enabled provider and revision, and requires separate confirmation to clear it', async () => {
  const { user, posts, open } = mount({ enabled: true })
  await open()
  expect(field('API 密钥').value).toBe('')
  expect(field('模型 ID').value).toBe('fixture-chat')
  await user.click(button('测试连接'))
  await screen.findByText(/测试通过/)
  expect(posts[0].body).toEqual({ provider: 'deepseek', revision: 'v1', model: 'fixture-chat' })
  await user.selectOptions(field('服务商'), 'openai')
  fill('模型 ID', 'other-model')
  expect(button('测试连接').disabled).toBe(true)
  expect(button('更新配置').disabled).toBe(true)
  await user.click(button('停用并清除'))
  await user.click(button('取消'))
  expect(posts).toHaveLength(1)
  await user.click(button('停用并清除'))
  await user.click(button('确认停用并清除'))
  await screen.findByText('未启用')
  expect(posts[1].path).toBe(localPath + '/clear')
  expect(posts[1].body).toEqual({ revision: 'v1' })
  await user.click(button('新建任务'))
  expect(button('远程 Agent').disabled).toBe(true)
})

it('rejects credentials in the model field and never retries a stale update', async () => {
  const { user, posts, open } = mount({
    enabled: true,
    respond: () => Response.json({ detail: 'stale ' + key }, { status: 409 }),
  })
  await open()
  fill('API 密钥', key)
  fill('模型 ID', key)
  await user.click(button('更新配置'))
  expect((await screen.findByRole('alert')).textContent).toContain('避免误填密钥')
  expect(posts).toHaveLength(0)
  fill('模型 ID', 'replacement-chat')
  await user.click(button('更新配置'))
  const warning = await screen.findByRole('alert')
  expect(warning.textContent).toContain('重新打开设置')
  expect(warning.textContent).not.toContain(key)
  expect(posts).toHaveLength(1)
  expect(posts[0].body).toMatchObject({ model: 'replacement-chat', revision: 'v1' })
  expect(screen.getByRole('region', { name: '当前配置' }).textContent).toContain('fixture-chat')
})

it('does not reflect untrusted errors or retry failures; manual IDs remain usable', async () => {
  const { user, posts, open } = mount({
    respond: (action) =>
      action === 'models'
        ? Response.json({ detail: 'error echoed ' + key }, { status: 502 })
        : undefined,
  })
  await open()
  fill('API 密钥', key)
  await user.click(button('获取模型列表'))
  const error = await screen.findByRole('alert')
  expect(error.textContent).not.toContain(key)
  expect(posts).toHaveLength(1)
  fill('模型 ID', 'invalid id')
  expect(button('测试连接').disabled).toBe(true)
  fill('模型 ID', 'manual-id')
  expect(button('启用模型').disabled).toBe(false)
  expect(screen.queryByRole('alert')).toBeNull()
})

it('aborts an in-flight provider operation on dismissal and does not retain input when reopened', async () => {
  let pending: AbortSignal | null | undefined
  const { open, user } = mount({
    respond: (_action, signal) => {
      pending = signal
      return new Promise<Response>((_, reject) =>
        signal?.addEventListener('abort', () => reject(Error('closed'))),
      )
    },
  })
  await open()
  fill('API 密钥', key)
  await user.click(button('获取模型列表'))
  expect(pending?.aborted).toBe(false)
  expect(field('服务商').matches(':disabled')).toBe(true)
  await user.click(button('关闭'))
  expect(pending?.aborted).toBe(true)
  await open()
  expect(field('API 密钥').value).toBe('')
})
