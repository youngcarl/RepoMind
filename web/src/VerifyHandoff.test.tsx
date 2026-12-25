import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { VerifyHandoff, verificationCommand } from './VerifyHandoff'

const id = '0123456789abcdef'.repeat(2)
const base = 'abcd'.repeat(16)
const patch = '7f'.repeat(32)
const context = 'beef'.repeat(16)
const review = {
  decision: 'approve' as const,
  actor: 'reviewer $(ignored)',
  comment: 'untrusted "name" ; ignored',
  at: '2026-05-01',
  handoff_version: 2,
  base_revision: base,
  patch_sha256: patch,
}
const repo = { id: 'repo-$()', name: 'archive -e fake.zip', revision: base }
const task = {
  id,
  repo_id: repo.id,
  status: 'approved' as const,
  mode: 'demo' as const,
  review,
  prompt: 'fake.zip --help',
  requested_by: 'untrusted',
  model: 'my endpoint',
}
const remote = { ...task, mode: 'remote' as const, context_digest: context }
const expected =
  'python -I -S scripts/verify_handoff.py repomind-' +
  id +
  '-handoff.zip --expect-task ' +
  id +
  ' --expect-base ' +
  base +
  ' --expect-patch ' +
  patch
const button = (name: string) => screen.getByRole('button', { name })
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  window.getSelection()?.removeAllRanges()
})

it('builds one exact command from the approved identifiers only, adding context for a bound receipt', () => {
  expect(verificationCommand({ task, repo })).toBe(expected)
  expect(verificationCommand({ task: { ...task, context_digest: null }, repo })).toBe(expected)
  expect(verificationCommand({ task: remote, repo })).toBe(expected + ' --expect-context ' + context)
  expect(verificationCommand({ task: { ...task, context_digest: context }, repo })).toBe(
    expected + ' --expect-context ' + context,
  )
})
it('rejects different repositories, mismatched baselines and inconsistent approval records', () => {
  expect(verificationCommand({ task, repo: { ...repo, id: 'other' } })).toBeNull()
  expect(verificationCommand({ task, repo: { ...repo, revision: patch } })).toBeNull()
  expect(verificationCommand({ task: { ...task, status: 'pending_review' }, repo })).toBeNull()
  expect(
    verificationCommand({ task: { ...task, review: { ...review, decision: 'reject' } }, repo }),
  ).toBeNull()
  expect(verificationCommand({ task: { ...task, review: null }, repo })).toBeNull()
})
it.each([undefined, 1, 3, '2', null])(
  'never suggests a v2 command for handoff version %s',
  (version) => {
    expect(
      verificationCommand({
        task: { ...task, review: { ...review, handoff_version: version as number } },
        repo,
      }),
    ).toBeNull()
  },
)
it.each([
  null,
  undefined,
  '',
  '0'.repeat(63),
  '0'.repeat(65),
  patch.toUpperCase(),
  patch + '\n',
  patch.slice(0, -1) + '\r',
  patch.slice(0, -1) + '\u2028',
  patch.slice(0, -2) + ' ;',
  patch.slice(0, -3) + '$()',
  patch.slice(0, -1) + '０',
  [patch],
])('rejects malformed digest case %# even if the repository mirrors it', (value) => {
  const field = value as string
  expect(
    verificationCommand({
      task: { ...task, review: { ...review, base_revision: field } },
      repo: { ...repo, revision: field },
    }),
  ).toBeNull()
  expect(
    verificationCommand({ task: { ...task, review: { ...review, patch_sha256: field } }, repo }),
  ).toBeNull()
  expect(verificationCommand({ task: { ...remote, context_digest: field }, repo })).toBeNull()
})
it.each([
  id + '\n',
  id.slice(0, -1) + '\n',
  id.slice(0, -1),
  id + 'a',
  id.toUpperCase(),
  id.slice(0, -2) + '&&',
  id.slice(0, -1) + ' ',
])('rejects malformed identifiers case %#', (value) => {
  expect(verificationCommand({ task: { ...task, id: value }, repo })).toBeNull()
})
it('supports keyboard disclosure and copies only the visible command without changing it', async () => {
  const user = userEvent.setup()
  const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined)
  render(<VerifyHandoff task={remote} repo={repo} />)
  const toggle = button('离线复核')
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  await user.tab()
  expect(document.activeElement).toBe(toggle)
  await user.keyboard('{Enter}')
  expect(toggle.getAttribute('aria-expanded')).toBe('true')
  const panel = screen.getByRole('region', { name: '离线复核说明' })
  expect(panel.id).toBe(toggle.getAttribute('aria-controls'))
  expect(panel.textContent).toContain('可信的 RepoMind 项目根目录')
  expect(panel.textContent).toContain('不验证签名，不执行源码或测试，不替代 CI')
  const command = panel.querySelector('code')!
  expect(command.textContent).toBe(expected + ' --expect-context ' + context)
  await user.tab()
  expect(document.activeElement).toBe(command)
  await user.tab()
  expect(document.activeElement).toBe(button('复制复核命令'))
  await user.keyboard('{Enter}')
  expect(write).toHaveBeenCalledTimes(1)
  expect(write).toHaveBeenCalledWith(command.textContent)
  expect(within(panel).getByRole('status').textContent).toContain('已复制')
  await user.click(toggle)
  expect(screen.queryByRole('region', { name: '离线复核说明' })).toBeNull()
})
it('falls back to selecting just the command after a clipboard denial, without exposing the error', async () => {
  const user = userEvent.setup()
  vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('private failure details'))
  render(<VerifyHandoff task={task} repo={repo} />)
  await user.click(button('离线复核'))
  await user.click(button('复制复核命令'))
  await screen.findByText(/复制失败/)
  expect(screen.queryByText(/private failure/)).toBeNull()
  expect(window.getSelection()?.toString()).toBe(expected)
  window.getSelection()?.removeAllRanges()
  await user.keyboard('{Control>}a{/Control}')
  expect(window.getSelection()?.toString()).toBe(expected)
})
it('does not offer a copy action on a missing version or absent remote context', async () => {
  const user = userEvent.setup()
  const view = render(
    <VerifyHandoff task={{ ...task, review: { ...review, handoff_version: undefined } }} repo={repo} />,
  )
  await user.click(button('离线复核'))
  expect(screen.getByText(/历史记录不含新版交付校验信息/)).toBeTruthy()
  expect(document.querySelector('code')).toBeNull()
  expect(screen.queryByRole('button', { name: '复制复核命令' })).toBeNull()
  view.rerender(<VerifyHandoff task={{ ...remote, context_digest: null }} repo={repo} />)
  expect(screen.getByText(/历史记录缺少必要/)).toBeTruthy()
  expect(document.querySelector('code')).toBeNull()
})

it('requires intake rather than model context for external handoffs and rejects mixed provenance', () => {
  const external = { ...task, mode: 'external' as const, review: { ...review, intake_digest: context } }
  expect(verificationCommand({ task: external, repo })).toBe(expected + ' --expect-intake ' + context)
  expect(verificationCommand({ task: { ...external, context_digest: context }, repo })).toBeNull()
  expect(verificationCommand({ task: { ...task, review: external.review }, repo })).toBeNull()
  for (const bad of [undefined, '', context + ';', context.slice(1), 'f'.repeat(63) + '\n']) {
    expect(
      verificationCommand({ task: { ...external, review: { ...review, intake_digest: bad } }, repo }),
    ).toBeNull()
  }
})
