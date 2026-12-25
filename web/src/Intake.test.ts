import { afterEach, expect, it, vi } from 'vitest'
import { bindPreview } from './intake'
import { patchDigest } from './diff'
import type { IntakePreview, Repo } from './api'
import { inspectDraft, patchFile, patchLimit } from './intake'
import { createApi, type IntakeInput } from './api'

const draft: IntakeInput = {
  repo_id: 'repo',
  revision: 'a'.repeat(64),
  producer: 'claude-code',
  prompt: '核对注释',
  patch: ' + diff\r\n',
}

afterEach(() => vi.unstubAllGlobals())

it('keeps patch bodies off URLs, uses no-store, and only places the idempotency key on submit', async () => {
  const api = createApi({ key: 'example' }, vi.fn())
  const signal = new AbortController().signal
  const fetchRequest = vi.fn(async (_url: string, _init: RequestInit) => Response.json({}))
  vi.stubGlobal('fetch', fetchRequest)
  await api.previewIntake(draft, signal)
  await api.submitIntake(draft, 'ticket', 'unique-key')
  await api.intakeReceipt('id/1', signal)
  expect(fetchRequest.mock.calls.map(([url]) => url)).toEqual([
    '/api/intake/preview',
    '/api/intake',
    '/api/tasks/id%2F1/intake',
  ])
  const [preview, submit, receipt] = fetchRequest.mock.calls.map(([, init]) => init)
  expect(preview.signal).toBe(signal)
  expect(receipt.signal).toBe(signal)
  expect(receipt.body).toBeUndefined()
  expect(preview.body).toBe(JSON.stringify(draft))
  expect(submit.body).toBe(JSON.stringify({ ...draft, ticket: 'ticket' }))
  for (const req of [preview, submit, receipt]) {
    expect(req.cache).toBe('no-store')
    expect(new Headers(req.headers).get('Authorization')).toBe('Bearer example')
    expect(new Headers(req.headers).get('Idempotency-Key')).toBe(req === submit ? 'unique-key' : null)
  }
})

it('propagates expired sessions during intake without retrying the patch', async () => {
  const expire = vi.fn()
  const stub = vi.fn(async () => Response.json({ detail: '登录失效' }, { status: 401 }))
  vi.stubGlobal('fetch', stub)
  await expect(
    createApi({ key: 'x' }, expire).submitIntake(draft, 'ticket', 'unique-key'),
  ).rejects.toThrow('登录失效')
  expect(expire).toHaveBeenCalledTimes(1)
  expect(stub).toHaveBeenCalledTimes(1)
})

it('counts unicode scalars for the prompt and UTF-8 bytes for patches, never silently truncating', () => {
  const prompt = ' 🧾'.repeat(750).trim() + '简'
  const patch = '中'.repeat(21845) + '\n'
  expect(inspectDraft({ prompt, patch })).toMatchObject({ ready: true, size: patchLimit, length: 1500 })
  expect(inspectDraft({ prompt: prompt + 'a', patch }).ready).toBe(false)
  expect(inspectDraft({ prompt, patch: patch + 'a' }).ready).toBe(false)
  expect(inspectDraft({ prompt: ' ', patch }).ready).toBe(false)
  for (const bad of ['', '   ', '\0', '\ud800'])
    expect(inspectDraft({ prompt, patch: bad }).ready).toBe(false)
})
it('rejects out-of-bounds files before reading, refusing corrupt and binary patch input', async () => {
  const read = vi.fn()
  for (const size of [0, 65537]) await expect(patchFile({ size, arrayBuffer: read })).rejects.toThrow()
  expect(read).not.toHaveBeenCalled()
  for (const bytes of [[0x80], [0], [0xef, 0xbb, 0xbf, 0x61]]) {
    await expect(
      patchFile({ size: bytes.length, arrayBuffer: async () => new Uint8Array(bytes).buffer }),
    ).rejects.toThrow()
  }
})
it('keeps CRLF and non-ASCII file contents byte-exact for the API', async () => {
  const text = ' b/中文.md\r\n+变更\r\n'
  const buffer = new TextEncoder().encode(text).buffer
  expect(await patchFile({ size: buffer.byteLength, arrayBuffer: async () => buffer })).toBe(text)
})

const webcrypto = (await vi.importActual<{ webcrypto: Crypto }>('node:crypto')).webcrypto
it('binds both input and normalized patch, repository, file list, producer and verdict before submit', async () => {
  vi.stubGlobal('crypto', webcrypto)
  const repo: Repo = {
    id: draft.repo_id,
    revision: draft.revision,
    sample: false,
    created_at: '',
    name: 'repo',
    files: [{ path: 'x.py', lines: 1, language: 'Python' }],
    symbols: 0,
    edges: [],
  }
  const diff = '--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n'
  const v: IntakePreview = {
    ...draft,
    diff,
    raw_sha256: await patchDigest(draft.patch),
    patch_sha256: await patchDigest(diff),
    paths: ['x.py'],
    candidate_revision: 'b'.repeat(64),
    submittable: true,
    ticket: 'f'.repeat(64),
    checks: [{ name: '静态', status: 'passed', detail: '' }],
    gate: {
      schema: 'repomind.gate/v1',
      verdict: 'pass',
      total: 0,
      findings: [],
      omitted: 0,
      base_revision: repo.revision,
      result_revision: 'b'.repeat(64),
      policy_digest: 'c'.repeat(64),
      patch_sha256: await patchDigest(diff),
      changed: ['x.py'],
      executed_tests: false,
    },
  }
  expect(await bindPreview(v, repo, draft)).toBe(v)
  for (const changes of [
    { ticket: '' },
    { paths: [] },
    { paths: ['other.py'] },
    { producer: 'codex' },
    { revision: 'f'.repeat(64) },
    { repo_id: 'other' },
    { candidate_revision: v.revision },
    { diff: diff + ' ' },
    { raw_sha256: v.patch_sha256 },
    { checks: [{ name: '检查', status: 'failed', detail: '' }] },
    { gate: { ...v.gate, total: 1 } },
    { gate: { ...v.gate, changed: ['other.py'] } },
    { gate: { ...v.gate, executed_tests: true } },
    { gate: { ...v.gate, policy_digest: 'wrong' } },
    { gate: { ...v.gate, patch_sha256: v.raw_sha256 } },
    { gate: { ...v.gate, result_revision: repo.revision } },
    { gate: { ...v.gate, schema: 'v2' } },
  ]) {
    await expect(bindPreview({ ...v, ...changes } as IntakePreview, repo, draft)).rejects.toThrow()
  }
  await expect(bindPreview(v, { ...repo, files: [] }, draft)).rejects.toThrow()
})
