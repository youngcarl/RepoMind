import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App } from './App'
import { quotaFixture } from './quota-fixture'
import type { Task, Thread } from './api'

const at = '2026-01-02T10:20:00Z'
const prompt = '修改结算金额规则'
const task: Task = {
  id: 'a',
  repo_id: 'shop',
  status: 'pending_review',
  mode: 'demo',
  model: null,
  prompt,
  requested_by: 'Dev',
  created_at: at,
  updated_at: at,
  refs: [],
  plan: [],
  summary: '',
  review: null,
  error: null,
  usage: { calls: 0, input_tokens: 0, output_tokens: 0 },
  checks: [{ name: '验证', status: 'passed', detail: '' }],
  diff: '--- a/x.py\n+++ b/x.py\n@@ -9,2 +9,2 @@\n context\n-old\n+new\n',
}
const anchor = { path: 'x.py', side: 'new' as const, line: 10 }
const issue: Thread = {
  ...anchor,
  id: 'thread-1',
  resolved_at: null,
  resolved_by: null,
  messages: [{ actor: 'QA', role: 'reviewer', at, body: '<img src=x>金额单位？' }],
}
const answer = { actor: 'Dev', role: 'developer' as const, at, body: '按分计价' }
const answered = { ...issue, messages: [...issue.messages, answer] }
const resolved = { ...answered, resolved_by: 'Second', resolved_at: at }
const stamp = { patch_sha256: 'sha', revision: 2 }
const button = (name: string) => screen.getByRole('button', { name })
const ready = (name: string) => screen.findByRole('button', { name })
const route = '/api/tasks/a/threads'
function mount({
  threads = [],
  actor = 'Second',
  role = 'reviewer',
  status = 'pending_review',
  conflict = false,
  fail = false,
}: {
  threads?: Thread[]
  actor?: string
  role?: string
  status?: Task['status']
  conflict?: boolean
  fail?: boolean
} = {}) {
  const posts: { url: string; body: unknown }[] = []
  let data = { ...stamp, threads }
  let current = { ...task, status }
  let eventReads = 0
  vi.stubGlobal('fetch', async (url: string, opts: RequestInit) => {
    const body = typeof opts.body === 'string' ? JSON.parse(opts.body) : undefined
    if (body) posts.push({ url, body })
    if (url === '/api/session')
      return Response.json({
        actor,
        role,
        demo: false,
        workspace: 'Studio',
        model: null,
        verification_enabled: true,
        remote_enabled: false,
      })
    if (url === '/api/quota') return Response.json(quotaFixture)
    if (url === '/api/repos')
      return Response.json([
        {
          id: 'shop',
          files: [],
          name: 'Example',
          revision: 'abcdef',
          sample: false,
          edges: [],
          symbols: 0,
        },
      ])
    if (url === '/api/tasks') return Response.json([current])
    if (url === '/api/tasks/a') return Response.json(current)
    if (url === '/api/tasks/a/events')
      return Response.json([
        { seq: 1, kind: 'thread_opened', message: '事件读取 ' + ++eventReads, paths: [], at },
      ])
    if (url === '/api/tasks/a/snapshot') return Response.json({ derivation: null, repo: null })
    if (url === '/api/tasks/a/review') {
      if (conflict) {
        conflict = false
        data = { ...data, revision: 3, threads: [issue] }
        return Response.json({ detail: '讨论已变化' }, { status: 409 })
      }
      current = {
        ...current,
        status: body.decision === 'approve' ? 'approved' : 'rejected',
        review: { ...body, actor, at },
      }
      return Response.json(current)
    }
    if (url.startsWith(route)) {
      if (fail) return Response.json({ detail: '讨论服务离线' }, { status: 503 })
      if (body) {
        if (conflict) {
          data = { ...data, revision: 5, threads: [resolved] }
          conflict = false
          return Response.json({ detail: '版本冲突' }, { status: 409 })
        }
        const item = url.endsWith('/reply')
          ? answered
          : url.endsWith('/resolve')
            ? resolved
            : {
                ...issue,
                side: body.side,
                line: body.line,
                messages: [{ ...issue.messages[0], body: body.body }],
              }
        data = { ...data, revision: data.revision + 1, threads: [item] }
      }
      return Response.json(data)
    }
    return Response.json({}, { status: 404 })
  })
  render(<App />)
  return { user: userEvent.setup(), posts }
}
beforeEach(() => {
  window.history.replaceState(null, '', '/#page=task&repo=shop&task=a')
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
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('anchors to changed rows only, trims and bounds the input, and renders plain text near the original line', async () => {
  const { user, posts } = mount()
  await user.click(await ready('发起讨论 x.py 旧行 10'))
  expect(screen.getAllByRole('button', { name: /^发起讨论 / })).toHaveLength(2)
  expect(button('发布讨论').hasAttribute('disabled')).toBe(true)
  const editor = screen.getByRole('textbox', { name: '讨论内容' })
  expect(editor.getAttribute('maxlength')).toBe('1000')
  await user.type(editor, '  旧逻辑？  ')
  await user.click(button('发布讨论'))
  await screen.findByText('旧逻辑？')
  expect(posts).toEqual([
    { url: route, body: { ...stamp, path: 'x.py', line: 10, side: 'old', body: '旧逻辑？' } },
  ])
  expect(screen.queryByRole('button', { name: '发起讨论 x.py 旧行 10' })).toBeNull()
  expect(screen.queryByRole('button', { name: '解决讨论' })).toBeNull()
  await user.click(button('评审讨论'))
  const file = document.querySelector('details')!
  file.open = false
  await user.click(button('定位讨论 x.py 旧行 10'))
  expect(file.open).toBe(true)
  expect(document.activeElement?.id).toBe('thread-thread-1')
})
it('only lets the task author reply once; thread text is inert', async () => {
  const { user, posts } = mount({ role: 'developer', actor: 'Dev', threads: [issue] })
  await user.click(await ready('回复讨论'))
  expect(document.querySelector('.thread-card img')).toBeNull()
  await user.type(screen.getByRole('textbox', { name: '回复内容' }), answer.body)
  await user.click(button('提交回复'))
  await screen.findByText(answer.body)
  expect(posts).toEqual([{ url: route + '/thread-1/reply', body: { ...stamp, body: answer.body } }])
  expect(screen.queryByRole('button', { name: /回复讨论|发起讨论|解决讨论/ })).toBeNull()
})
it('lets a different reviewer resolve after reply and submits the resulting revision on approval', async () => {
  const { user, posts } = mount({ threads: [answered] })
  await user.click(await ready('解决讨论'))
  await screen.findByText('已解决')
  await user.click(button('评审变更'))
  const dialog = within(await screen.findByRole('dialog'))
  await user.type(dialog.getByRole('textbox'), '核对完成')
  await user.click(dialog.getByRole('button', { name: '确认通过' }))
  await screen.findByRole('button', { name: '下载补丁' })
  expect(posts).toEqual([
    { url: route + '/thread-1/resolve', body: stamp },
    {
      url: '/api/tasks/a/review',
      body: {
        decision: 'approve',
        comment: '核对完成',
        thread_revision: 3,
        patch_sha256: stamp.patch_sha256,
      },
    },
  ])
  expect(screen.queryByRole('button', { name: /发起讨论/ })).toBeNull()
})
it('blocks approval with open threads but preserves rejection and read-only history', async () => {
  const { user, posts } = mount({ threads: [issue] })
  await screen.findByText(issue.messages[0].body)
  await user.click(button('评审变更'))
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByRole('button', { name: '通过' }).hasAttribute('disabled')).toBe(true)
  await user.type(dialog.getByRole('textbox'), '需修改')
  expect(dialog.getByRole('button', { name: '确认通过' }).hasAttribute('disabled')).toBe(true)
  await user.click(dialog.getByRole('button', { name: '驳回' }))
  await user.click(dialog.getByRole('button', { name: '确认驳回' }))
  await screen.findByText('评审已结束 · 只读')
  expect(posts[0].body).toEqual({ decision: 'reject', comment: '需修改' })
  expect(screen.queryByRole('button', { name: /发起讨论/ })).toBeNull()
})
it('recovers the latest revision from a 409 instead of replaying a mutation', async () => {
  const { user, posts } = mount({ threads: [answered], conflict: true })
  await user.click(await ready('解决讨论'))
  await screen.findByText('已解决')
  expect(posts).toHaveLength(1)
  expect(screen.queryByRole('button', { name: '解决讨论' })).toBeNull()
  await user.click(button('评审变更'))
  await user.type(screen.getByRole('dialog').querySelector('textarea')!, '核对')
  await user.click(button('确认通过'))
  await waitFor(() => expect(posts.at(-1)?.body).toMatchObject({ thread_revision: 5 }))
})
it.each([
  { role: 'developer', actor: 'Other', status: 'pending_review' as const },
  { role: 'reviewer', actor: 'Dev', status: 'pending_review' as const },
  { role: 'reviewer', actor: 'Second', status: 'approved' as const },
])('hides write controls for $actor · $status', async (settings) => {
  mount({ ...settings, threads: [issue] })
  await screen.findByText(issue.messages[0].body)
  expect(screen.queryByRole('button', { name: /回复讨论|发起讨论|解决讨论/ })).toBeNull()
  if (settings.actor === 'Dev') expect(button('评审变更').hasAttribute('disabled')).toBe(true)
})
it('preserves the approval choice and comment if another reviewer adds a thread before submission', async () => {
  const { user, posts } = mount({ conflict: true })
  await user.click(await ready('评审变更'))
  const dialog = within(await screen.findByRole('dialog'))
  await user.type(dialog.getByRole('textbox'), '人工核对完成')
  await user.click(dialog.getByRole('button', { name: '确认通过' }))
  await dialog.findByText(/有 1 条讨论待解决/)
  expect(dialog.getByRole('button', { name: '确认通过' }).hasAttribute('disabled')).toBe(true)
  expect(dialog.queryByRole('button', { name: '确认驳回' })).toBeNull()
  expect((dialog.getByRole('textbox') as HTMLTextAreaElement).value).toBe('人工核对完成')
  expect(posts[0].body).toEqual({
    decision: 'approve',
    comment: '人工核对完成',
    patch_sha256: stamp.patch_sha256,
  })
  expect(posts).toHaveLength(1)
})
it('updates cached events after discussion writes and supports manual refresh without a new event stream', async () => {
  const { user } = mount({ threads: [answered] })
  await user.click(await ready('运行轨迹'))
  await screen.findByText('事件读取 1')
  await user.click(button('刷新轨迹'))
  await screen.findByText('事件读取 2')
  await user.click(screen.getByRole('button', { name: /代码变更/ }))
  await user.click(await ready('解决讨论'))
  await screen.findByText('已解决')
  await user.click(button('运行轨迹'))
  await screen.findByText('事件读取 3')
})
it('blocks approval on fetch errors and provides a retry', async () => {
  const { user } = mount({ fail: true })
  await screen.findByText('讨论服务离线')
  await user.click(button('评审变更'))
  const dialog = within(await screen.findByRole('dialog'))
  await dialog.findByText(/讨论读取失败/)
  expect(dialog.getByRole('button', { name: '通过' }).hasAttribute('disabled')).toBe(true)
  expect(dialog.getByRole('button', { name: '刷新讨论' })).toBeTruthy()
})
