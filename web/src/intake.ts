import { producers, type IntakeInput, type IntakePreview, type IntakeReport, type Repo } from './api'
import { parseDiff, patchDigest } from './diff'

export const patchLimit = 65536
export const promptLimit = 1500
const bytes = (value: string) => new TextEncoder().encode(value).byteLength

export function inspectDraft({ patch, prompt }: Pick<IntakeInput, 'patch' | 'prompt'>) {
  const length = Array.from(prompt.trim()).length
  const size = bytes(patch)
  const problem =
    length > promptLimit
      ? '说明超过 1,500 字。'
      : size > patchLimit
        ? '补丁超过 64 KiB，请缩小范围。'
        : patch.includes('\u0000')
          ? '仅支持文本补丁。'
          : /[\ud800-\udfff]/u.test(patch + prompt)
            ? '文本含无效的 Unicode 字符。'
            : ''
  return { size, length, problem, ready: !problem && length > 0 && !!patch.trim() }
}

// Preserve the original line endings; File.text() would silently replace invalid UTF-8.
export async function patchFile(file: Pick<File, 'size' | 'arrayBuffer'>) {
  if (file.size > patchLimit) throw new Error('文件超过 64 KiB，未读取内容。')
  if (!file.size) throw new Error('补丁文件为空。')
  const buffer = await file.arrayBuffer()
  let text: string
  try {
    text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(buffer)
  } catch {
    throw new Error('文件须为 UTF-8 文本，请检查导出编码。')
  }
  if (text.startsWith('\ufeff')) throw new Error('文件带有 BOM，请导出为不带 BOM 的 UTF-8。')
  if (!text.trim() || text.includes('\u0000')) throw new Error('文件为空白或非文本补丁。')
  return text
}

const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim()
const digest = (value: unknown) => text(value) && /^[0-9a-f]{64}$/.test(value)
export function validGate(gate: IntakeReport['gate'], paths: string[]) {
  if (
    !gate ||
    gate.schema !== 'repomind.gate/v1' ||
    !['pass', 'review', 'block'].includes(gate.verdict) ||
    !Array.isArray(gate.findings) ||
    !Number.isSafeInteger(gate.total) ||
    gate.total < gate.findings.length ||
    gate.findings.length > 100 ||
    gate.omitted !== gate.total - gate.findings.length ||
    !Array.isArray(gate.changed) ||
    gate.changed.length !== paths.length ||
    gate.changed.some((p, i) => p !== paths[i]) ||
    !digest(gate.policy_digest) ||
    !digest(gate.result_revision) ||
    gate.base_revision === gate.result_revision ||
    gate.executed_tests !== false ||
    (gate.verdict === 'block' && !gate.findings.some((f) => f?.severity === 'block')) ||
    (gate.verdict === 'pass') !== (gate.total === 0) ||
    (gate.total > 0 && !gate.findings.length)
  )
    return false
  return gate.findings.every(
    (f) =>
      f &&
      text(f.message) &&
      text(f.code) &&
      (f.severity === 'review' || (f.severity === 'block' && gate.verdict === 'block')) &&
      paths.includes(f.path) &&
      Number.isSafeInteger(f.line) &&
      f.line > 0 &&
      (f.side === undefined || f.side === 'before' || f.side === 'after'),
  )
}
export async function verifyReport(data: IntakeReport, repo: Repo) {
  const invalid = '预览与当前基线、变更或风险报告不一致，请重新核对。'
  if (
    !data ||
    data.repo_id !== repo.id ||
    data.revision !== repo.revision ||
    !digest(data.revision) ||
    !digest(data.candidate_revision) ||
    data.candidate_revision === data.revision ||
    !digest(data.raw_sha256) ||
    !digest(data.patch_sha256) ||
    !Object.hasOwn(producers, data.producer) ||
    !text(data.diff) ||
    bytes(data.diff) > patchLimit ||
    (await patchDigest(data.diff)) !== data.patch_sha256 ||
    !Array.isArray(data.paths) ||
    !data.paths.length ||
    data.paths.length > 4 ||
    new Set(data.paths).size !== data.paths.length ||
    !Array.isArray(data.checks) ||
    !data.checks.length ||
    !data.checks.every(
      (c) =>
        c &&
        text(c.name) &&
        typeof c.detail === 'string' &&
        ['passed', 'failed', 'skipped'].includes(c.status),
    ) ||
    !validGate(data.gate, data.paths) ||
    data.gate.base_revision !== repo.revision ||
    data.gate.patch_sha256 !== data.patch_sha256 ||
    data.gate.result_revision !== data.candidate_revision ||
    typeof data.submittable !== 'boolean' ||
    (data.submittable &&
      (data.gate.verdict === 'block' || data.checks.some((c) => c.status === 'failed')))
  )
    throw new Error(invalid)
  const files = parseDiff(data.diff)
  if (
    files.length !== data.paths.length ||
    files.some(
      (f, i) =>
        f.created ||
        f.removed ||
        f.path !== data.paths[i] ||
        !repo.files.some((item) => item.path === f.path) ||
        (!f.added && !f.deleted),
    )
  )
    throw new Error(invalid)
}
export async function bindPreview(data: IntakePreview, repo: Repo, input: IntakeInput) {
  await verifyReport(data, repo)
  if (
    data.producer !== input.producer ||
    data.raw_sha256 !== (await patchDigest(input.patch)) ||
    data.repo_id !== input.repo_id ||
    data.revision !== input.revision ||
    (data.submittable && !digest(data.ticket))
  )
    throw new Error('预览与输入不符或缺少送审凭据，请重新预览。')
  return data
}

// Deliberately leaves boundary tests for the reviewer to ask about.
export const sampleIntake = {
  producer: 'other',
  prompt: '订单满 200 元减 20 元，退款订单除外。请特别核对金额单位与门槛边界。',
  patch: [
    '--- a/shop/pricing.py',
    '+++ b/shop/pricing.py',
    '@@ -17,7 +17,9 @@',
    ' ',
    ' def discount_for(subtotal_cents: int, status: OrderStatus) -> int:',
    '     """返回整单优惠额，单位为分。"""',
    '-    return 0',
    '+    if status == OrderStatus.REFUNDED:',
    '+        return 0',
    '+    return 2000 if subtotal_cents >= 20000 else 0',
    ' ',
    ' ',
    ' def quote(order: Order) -> Quote:',
    '',
  ].join('\n'),
} as const
