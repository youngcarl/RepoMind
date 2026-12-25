import { ArrowUpRight, FileDiff } from 'lucide-react'
import type { CallImpact, CallSignature, CallStatus, Repo } from './api'
import type { Patch } from './diff'
import { AdvisoryCounts, ProposalHashes } from './TestChanges'
import './call-review.css'

const labels: Record<CallStatus, string> = {
  incompatible: '不兼容',
  async_changed: '异步约定变化',
  removed: '函数已移除',
  compatible: '兼容',
  unknown: '无法确定',
  baseline_invalid: '基准已不匹配',
}
const risk = (s: CallStatus) => s === 'incompatible' || s === 'async_changed' || s === 'removed'
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const line = (n: number, max: number | undefined) => max !== undefined && count(n) && n > 0 && n <= max
const signature = (s: CallSignature, max: number) =>
  !!s && line(s.line, max) && typeof s.signature === 'string' && !!s.signature.trim()

export function validCallImpact(data: CallImpact, repo: Repo, patches: Patch[]) {
  const files = new Map(repo.files.map((f) => [f.path, f.lines]))
  const delta = new Map(patches.map((p) => [p.path, p.added - p.deleted]))
  if (
    !count(data.omitted) ||
    !Array.isArray(data.items) ||
    data.items.length > 60 ||
    !Array.isArray(data.unparsed) ||
    new Set(data.unparsed).size !== data.unparsed.length ||
    !data.unparsed.every((p) => files.has(p))
  )
    return false
  const seen = new Set<string>()
  return data.items.every((item) => {
    if (
      !item ||
      !delta.has(item.path) ||
      !files.has(item.path) ||
      data.unparsed.includes(item.path) ||
      typeof item.name !== 'string' ||
      !item.name.trim() ||
      !count(item.omitted) ||
      !Array.isArray(item.calls) ||
      item.calls.length > 30
    )
      return false
    const id = JSON.stringify([item.path, item.name])
    if (seen.has(id)) return false
    seen.add(id)
    const max = files.get(item.path)!
    if (
      !signature(item.before, max) ||
      (item.after !== null && !signature(item.after, max + delta.get(item.path)!))
    )
      return false
    // Multiple distinct calls can share the same path and line.
    return item.calls.every(
      (c) =>
        !!c &&
        line(c.line, files.get(c.path)) &&
        typeof c.status === 'string' &&
        Object.hasOwn(labels, c.status) &&
        (item.after
          ? c.status !== 'removed'
          : ['removed', 'unknown', 'baseline_invalid'].includes(c.status)),
    )
  })
}

type Props = {
  data: CallImpact
  openDiff: (path: string) => void
  openSource: (path: string, start: number, end: number) => void
}
export function CallReview({ data, openDiff, openSource }: Props) {
  const calls = data.items.flatMap((item) => item.calls)
  const risks = calls.filter((c) => risk(c.status)).length
  const compatible = calls.filter((c) => c.status === 'compatible').length
  const changed = new Set(data.changed)
  return (
    <div className="test-audit call-audit">
      <section aria-label="调用摘要" className="test-overview">
        <AdvisoryCounts
          entries={[
            ['风险调用', risks],
            ['待确认', calls.length - risks - compatible],
            ['兼容', compatible],
            ['签名变更', data.items.length],
          ]}
        />
        <p>
          仅统计已展示的公开顶层 Python
          函数与基准调用点。按变更前后签名静态核对，不代表运行时一定失败或成功。动态调用可能遗漏；调用方文件有变更时，请同时核对提案。
        </p>
        {data.omitted > 0 && <p>仅展示前 60 个函数，另有 {data.omitted} 个未展示。</p>}
        <ProposalHashes data={data} />
        {!!data.unparsed.length && (
          <details className="test-unparsed">
            <summary>{data.unparsed.length} 个文件未解析，结果可能不完整</summary>
            {data.unparsed.map((path) => (
              <button
                key={path}
                className="link"
                onClick={() => openSource(path, 0, 0)}
                aria-label={'基准源码 ' + path}
              >
                <code>{path}</code>
                <ArrowUpRight size={13} />
              </button>
            ))}
          </details>
        )}
      </section>
      {!data.items.length ? (
        <p className="empty">未发现公开顶层函数的签名变更。</p>
      ) : (
        data.items.map(({ path, name, before, after, calls, omitted }) => {
          const id = path + ' ' + name
          return (
            <article key={id} aria-label={id}>
              <header>
                <code>{name}</code>
                <small>{after ? '签名变更' : '函数移除'}</small>
              </header>
              <code>{path}</code>
              <div className="call-signatures">
                <div>
                  <span>基准 L{before.line}</span>
                  <code>{before.signature}</code>
                </div>
                <div>
                  <span>提案{after ? ' L' + after.line : ''}</span>
                  <code>{after?.signature ?? '已移除'}</code>
                </div>
              </div>
              <div className="test-links">
                <button
                  className="link"
                  onClick={() => openDiff(path)}
                  aria-label={'查看提案变更 ' + id}
                >
                  <FileDiff size={14} />
                  查看提案变更
                </button>
                <button
                  className="link"
                  onClick={() => openSource(path, before.line, before.line)}
                  aria-label={'基准定义 ' + path + ' L' + before.line}
                >
                  基准定义
                  <ArrowUpRight size={13} />
                </button>
              </div>
              {calls.length ? (
                <ul aria-label="基准调用点">
                  {calls.map((c, i) => (
                    <li key={i}>
                      <span
                        className={
                          risk(c.status)
                            ? 'risk'
                            : c.status === 'compatible'
                              ? 'compatible'
                              : 'uncertain'
                        }
                      >
                        {labels[c.status]}
                      </span>
                      <button
                        onClick={() => openSource(c.path, c.line, c.line)}
                        aria-label={'基准调用 ' + c.path + ' L' + c.line}
                      >
                        <code>
                          {c.path}:{c.line}
                        </code>
                        <ArrowUpRight size={13} />
                      </button>
                      {changed.has(c.path) && (
                        <button
                          className="link"
                          onClick={() => openDiff(c.path)}
                          aria-label={'查看调用方变更 ' + c.path}
                        >
                          <FileDiff size={13} />
                          文件有变更
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p>未识别到基准调用点。</p>
              )}
              {omitted > 0 && <p>另有 {omitted} 处基准调用未展示。</p>}
            </article>
          )
        })
      )}
    </div>
  )
}
