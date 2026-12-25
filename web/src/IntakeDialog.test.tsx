import { afterEach, beforeEach, it, vi, expect } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import type { Task, Repo, IntakePreview } from './api'
import { patchDigest } from './diff'

const webcrypto = (await vi.importActual<{ webcrypto: Crypto }>('node:crypto')).webcrypto
const repo: Repo = {
  id: 'repo',
  revision: 'a'.repeat(64),
  sample: true,
  name: 'Orbit',
  created_at: '2026-01-01',
  files: [{ path: 'a.py', lines: 1, language: 'python' }],
  symbols: 0,
  edges: [],
}
const patch = '--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n'
const prompt = '修改标识'
const input = { repo_id: repo.id, revision: repo.revision, prompt, producer: 'cursor' as const, patch }

async function preview(changes: Partial<IntakePreview> = {}): Promise<IntakePreview> {
  const hash = await patchDigest(patch)
  return {
    ...input,
    diff: patch,
    raw_sha256: hash,
    patch_sha256: hash,
    paths: ['a.py'],
    candidate_revision: 'b'.repeat(64),
    ticket: 'f'.repeat(64),
    checks: [
      { name: '语法', status: 'passed', detail: '通过' },
      { name: '容器测试', status: 'skipped', detail: '仅静态检查' },
    ],
    gate: {
      schema: 'repomind.gate/v1',
      verdict: 'pass',
      findings: [],
      total: 0,
      omitted: 0,
      base_revision: repo.revision,
      result_revision: 'b'.repeat(64),
      policy_digest: 'c'.repeat(64),
      patch_sha256: hash,
      changed: ['a.py'],
      executed_tests: false,
    },
    submittable: true,
    ...changes,
  }
}

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
  history.replaceState({}, '', '/#repo=repo&page=tasks')
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})
type Route = (url: string, options: RequestInit) => Promise<Response>
function mount(route: Route = async () => Response.json(await preview()), reviewer = false) {
  const requests: Array<[string, RequestInit]> = []
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    if (url === '/api/session')
      return Response.json({
        workspace: 'Lab',
        actor: reviewer ? 'QA' : 'Dev',
        role: reviewer ? 'reviewer' : 'developer',
        demo: true,
        remote_enabled: false,
        model: null,
        verification_enabled: false,
      })
    if (url === '/api/repos') return Response.json([repo])
    if (url === '/api/tasks') return Response.json([])
    requests.push([url, options])
    return route(url, options)
  })
  render(<App />)
  return { requests, user: userEvent.setup() }
}
const button = (name: string) => screen.getByRole('button', { name })
const write = (name: string, value: string) =>
  fireEvent.change(screen.getByLabelText(name), { target: { value } })
async function draft(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '导入补丁' }))
  await user.selectOptions(screen.getByRole('combobox'), 'cursor')
  write('变更说明', prompt)
  write('Git 差异', patch)
}
it('requires an explicit preview and discards it whenever input changes', async () => {
  const { user, requests } = mount()
  await draft(user)
  expect(requests).toHaveLength(0)
  await user.click(button('预览补丁'))
  expect(await screen.findByText('可送审 · 1 个文件')).toBeTruthy()
  expect(requests[0][0]).toBe('/api/intake/preview')
  expect(JSON.parse(String(requests[0][1].body))).toEqual(input)
  write('变更说明', '不同的需求')
  expect(screen.queryByText('可送审 · 1 个文件')).toBeNull()
  expect(requests).toHaveLength(1)
})
it('cancels stale previews even when the transport returns late', async () => {
  let resolve!: (r: Response) => void
  const { user, requests } = mount(() => new Promise((r) => (resolve = r)))
  await draft(user)
  await user.click(button('预览补丁'))
  write('Git 差异', 'another')
  expect(requests[0][1].signal?.aborted).toBe(true)
  await act(async () => resolve(Response.json(await preview())))
  expect(screen.queryByText('可送审 · 1 个文件')).toBeNull()
})
it('does not offer developer import actions to reviewers', async () => {
  mount(undefined, true)
  expect(await screen.findByRole('button', { name: '切换仓库' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '导入补丁' })).toBeNull()
})

it('separates blocking risks, truncated reports and skipped checks from passing static tests', async () => {
  const gate: IntakePreview['gate'] = {
    ...(await preview()).gate,
    omitted: 1,
    verdict: 'block',
    total: 3,
    findings: [
      { severity: 'block', code: 'weak', line: 3, path: 'a.py', message: '断言被替换', side: 'before' },
      { severity: 'review', code: 'api', line: 4, path: 'a.py', message: '方法名变更', side: 'after' },
    ],
  }
  const { user } = mount(async () => Response.json(await preview({ gate, submittable: false })))
  await draft(user)
  await user.click(button('预览补丁'))
  expect(await screen.findByText('暂不可送审 · 1 个文件')).toBeTruthy()
  expect(screen.getByText(/仅展示返回的 2 项/)).toBeTruthy()
  expect(screen.getByText('跳过')).toBeTruthy()
  expect(screen.getByText('断言被替换')).toBeTruthy()
  await user.click(button('只看阻断项'))
  expect(screen.queryByText('方法名变更')).toBeNull()
  await user.click(button('显示全部风险'))
  expect(screen.getByText('方法名变更')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '提交独立评审' })).toBeNull()
})

it('opens a closed diff and locates old vs new lines without confusing the two sides', async () => {
  const gate: IntakePreview['gate'] = {
    ...(await preview()).gate,
    verdict: 'review',
    total: 3,
    findings: [
      { severity: 'review', code: 'api', line: 1, path: 'a.py', message: '旧版', side: 'before' },
      { severity: 'review', code: 'api', line: 1, path: 'a.py', message: '新版', side: 'after' },
      { severity: 'review', code: 'api', line: 8, path: 'a.py', message: '未显示', side: 'after' },
    ],
  }
  const { user, requests } = mount(async () => Response.json(await preview({ gate })))
  await draft(user)
  await user.click(button('预览补丁'))
  await screen.findByText('可送审 · 1 个文件')
  const details = document.querySelector('details.diff') as HTMLDetailsElement
  details.open = false
  await user.click(screen.getByRole('button', { name: /原文件第 1 行/ }))
  expect(details.open).toBe(true)
  expect(document.activeElement?.textContent).toContain('old')
  await user.click(screen.getByRole('button', { name: /修改后第 1 行/ }))
  expect(document.activeElement?.textContent).toContain('new')
  await user.click(screen.getByRole('button', { name: /修改后第 8 行/ }))
  expect(document.activeElement?.tagName).toBe('SUMMARY')
  expect(screen.getByText(/该位置不在差异中/)).toBeTruthy()
  expect(requests).toHaveLength(1)
})

const accepted: Task = {
  id: 'd'.repeat(32),
  mode: 'external',
  repo_id: repo.id,
  requested_by: 'Dev',
  prompt,
  model: null,
  status: 'pending_review',
  usage: { calls: 0, input_tokens: 0, output_tokens: 0 },
  checks: [],
  refs: [],
  review: null,
  created_at: '2026-02-01',
  updated_at: '2026-02-01',
  diff: patch,
  summary: '接收提案',
  plan: [],
  error: null,
}
async function confirmDraft(user: ReturnType<typeof userEvent.setup>) {
  await draft(user)
  await user.click(button('预览补丁'))
  await screen.findByText('可送审 · 1 个文件')
  expect((button('提交独立评审') as HTMLButtonElement).disabled).toBe(true)
  await user.click(screen.getByRole('checkbox', { name: /我已核对/ }))
  await user.click(button('提交独立评审'))
}

it('reuses one idempotency key across ambiguous failures and presents the verified pending task', async () => {
  let submitted = 0
  const { user, requests } = mount(async (url) => {
    if (url.endsWith('/preview')) return Response.json(await preview())
    if (url === '/api/intake' && submitted++ === 0) throw new Error('offline')
    if (url.endsWith('/threads'))
      return Response.json({ threads: [], revision: 0, patch_sha256: await patchDigest(patch) })
    return Response.json(accepted)
  })
  await confirmDraft(user)
  await screen.findByText(/连接失败/)
  await user.click(button('提交独立评审'))
  expect(await screen.findByRole('heading', { name: prompt })).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText('变更依据')).toBeNull()
  const posts = requests.filter(([url]) => url === '/api/intake')
  expect(posts).toHaveLength(2)
  const keys = posts.map(([, opts]) => new Headers(opts.headers).get('Idempotency-Key'))
  expect(keys[0]).toBeTruthy()
  expect(keys[0]).toBe(keys[1])
  expect(JSON.parse(String(posts[1][1].body))).toEqual({ ...input, ticket: 'f'.repeat(64) })
  expect(location.href).not.toContain('ticket')
  expect(location.hash).toContain(accepted.id)
})
it('invalidates stale tickets after a 409 and requires new consent', async () => {
  const { user } = mount(async (url) =>
    url.endsWith('/preview')
      ? Response.json(await preview())
      : Response.json({ detail: '凭据已变更' }, { status: 409 }),
  )
  await confirmDraft(user)
  await screen.findByText('凭据已变更')
  expect(screen.queryByRole('button', { name: '提交独立评审' })).toBeNull()
  await user.click(button('预览补丁'))
  expect(
    ((await screen.findByRole('button', { name: '提交独立评审' })) as HTMLButtonElement).disabled,
  ).toBe(true)
})

async function reviewerFlow(broken = false) {
  history.replaceState({}, '', '/#repo=repo&page=task&task=' + accepted.id)
  const { user, requests } = mount(async (url) => {
    if (url.endsWith('/threads'))
      return Response.json({ threads: [], revision: 0, patch_sha256: await patchDigest(patch) })
    if (url.endsWith('/intake'))
      return Response.json({
        ...(await preview({ checks: [{ name: '静态', detail: '语法正确', status: 'passed' }] })),
        task_id: broken ? 'different' : accepted.id,
      })
    return Response.json({
      ...accepted,
      checks: [{ name: '静态', detail: '语法正确', status: 'passed' }],
    })
  }, true)
  const open = await screen.findByRole('button', { name: '导入凭据' })
  expect(requests.find(([url]) => url.endsWith('/intake'))).toBeUndefined()
  return { user, open }
}
it('shows the bound external receipt on demand and rechecks it when approving', async () => {
  const { user, open } = await reviewerFlow()
  await user.click(open)
  expect(await screen.findByText(/已核对送审记录/)).toBeTruthy()
  await user.click(button('关闭'))
  await user.click(button('评审变更'))
  await screen.findByText(/自报来源：Cursor/)
  await user.type(screen.getByLabelText('评审意见'), '已核对差异')
  expect((button('确认通过') as HTMLButtonElement).disabled).toBe(false)
})
it('reject remains available if a different task receipt blocks approval', async () => {
  const { user } = await reviewerFlow(true)
  await user.click(button('评审变更'))
  await screen.findByText(/导入凭据与任务/)
  await user.type(screen.getByLabelText('评审意见'), '请确认提交版本')
  expect((button('确认通过') as HTMLButtonElement).disabled).toBe(true)
  await user.click(button('驳回'))
  expect((button('确认驳回') as HTMLButtonElement).disabled).toBe(false)
})

it('fills the sample only on user action without overwriting edits or sending a request', async () => {
  const { user, requests } = mount()
  await user.click(await screen.findByRole('button', { name: '导入补丁' }))
  await user.click(button('填入示例'))
  expect((screen.getByLabelText('Git 差异') as HTMLTextAreaElement).value).toContain(
    '+++ b/shop/pricing.py',
  )
  expect(screen.queryByRole('button', { name: '填入示例' })).toBeNull()
  expect(requests).toHaveLength(0)
})
it('keeps exact file bytes in preview and does not send the local filename', async () => {
  const { user, requests } = mount()
  await draft(user)
  const text = patch.replaceAll('\n', '\r\n')
  const buffer = new TextEncoder().encode(text).buffer
  const file = { size: buffer.byteLength, name: 'local-name.patch', arrayBuffer: async () => buffer }
  await act(async () => {
    fireEvent.change(screen.getByLabelText('选择补丁文件'), { target: { files: [file] } })
  })
  expect(requests).toHaveLength(0)
  await user.click(button('预览补丁'))
  expect(JSON.parse(String(requests[0][1].body))).toEqual({ ...input, patch: text })
  expect(await screen.findByText(/预览与输入不符/)).toBeTruthy()
})
it('never overwrites newer manual edits when a file read completes late', async () => {
  const { user } = mount()
  await draft(user)
  let resolve!: (buffer: ArrayBuffer) => void
  const file = { size: 3, arrayBuffer: () => new Promise<ArrayBuffer>((r) => (resolve = r)) }
  fireEvent.change(screen.getByLabelText('选择补丁文件'), { target: { files: [file] } })
  expect((button('预览补丁') as HTMLButtonElement).disabled).toBe(true)
  write('Git 差异', 'newer edit')
  await act(async () => resolve(new TextEncoder().encode('old').buffer))
  expect((screen.getByLabelText('Git 差异') as HTMLTextAreaElement).value).toBe('newer edit')
})

it.each([false, true])(
  'requests current policy only when opened, checking patch identity (stale=%s)',
  async (stale) => {
    history.replaceState({}, '', '/#repo=repo&page=task&task=' + accepted.id)
    const { user, requests } = mount(async (url) => {
      if (url.endsWith('/threads'))
        return Response.json({ threads: [], revision: 0, patch_sha256: await patchDigest(patch) })
      if (url.endsWith('/gate')) {
        const { gate } = await preview()
        return Response.json({ ...gate, patch_sha256: stale ? 'e'.repeat(64) : gate.patch_sha256 })
      }
      return Response.json({ ...accepted, mode: 'demo' })
    })
    const trigger = await screen.findByRole('button', { name: '按当前策略复查' })
    expect(requests.filter(([url]) => url.endsWith('/gate'))).toHaveLength(0)
    await user.click(trigger)
    if (stale) expect(await screen.findByText(/当前报告与仓库或补丁不一致/)).toBeTruthy()
    else expect(await screen.findByText('未命中规则')).toBeTruthy()
    expect(requests.filter(([url]) => url.endsWith('/gate'))).toHaveLength(1)
  },
)
