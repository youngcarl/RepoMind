import { Feature } from './Feature'
import { lazy, useEffect, useRef, useState } from 'react'
import { ListOrdered, Check, FileCode2, Braces, LoaderCircle, Pin, ScanSearch } from 'lucide-react'
import {
  useApi,
  type ContextCoverage,
  type ContextPreview,
  type CoverageCandidate,
  type Repo,
} from './api'

const Rehearsal = lazy(() => import('./Rehearsal'))
export type CheckScope = {
  scope: ContextPreview
  prompt: string
  repo: Repo
  disabled: boolean
  pin: (path: string) => void
}
type Props = CheckScope
const states = { missing: '允许范围内未找到', ambiguous: '存在歧义', unique: '唯一匹配' }
const grades = { full: '完整覆盖', partial: '部分覆盖', none: '未覆盖' }
const natural = (n: number) => Number.isSafeInteger(n) && n >= 0

function matches(result: ContextCoverage, { scope, prompt, repo }: Props) {
  const pins = scope.pinned_paths ?? []
  // Coverage can legitimately suggest an allowed file outside the current
  // inventory. Never display evidence from another snapshot or exclusion.
  const allowed = new Set(repo.files.map((file) => file.path))
  for (const path of scope.excluded_paths) allowed.delete(path)
  function candidate(c: CoverageCandidate) {
    return (
      !!c &&
      allowed.has(c.path) &&
      (c.symbol === null || typeof c.symbol === 'string') &&
      natural(c.start) &&
      natural(c.end) &&
      c.end >= c.start &&
      (c.start > 0 || c.end === 0) &&
      Object.hasOwn(grades, c.planning) &&
      Object.hasOwn(grades, c.reserved) &&
      c.pinned === pins.includes(c.path) &&
      typeof c.can_pin === 'boolean' &&
      !(c.can_pin && (c.pinned || pins.length >= 2 || !c.start))
    )
  }
  return (
    result &&
    result.digest === scope.digest &&
    natural(result.omitted) &&
    Array.isArray(result.items) &&
    result.items.length <= 16 &&
    result.items.every(
      (item) =>
        !!item &&
        typeof item.mention === 'string' &&
        !!item.mention &&
        prompt.includes(item.mention) &&
        (item.kind === 'path' || item.kind === 'symbol') &&
        natural(item.total) &&
        item.state === (item.total === 0 ? 'missing' : item.total === 1 ? 'unique' : 'ambiguous') &&
        Array.isArray(item.candidates) &&
        item.candidates.length <= Math.min(5, item.total) &&
        (item.total === 0 || item.candidates.length > 0) &&
        item.candidates.every(candidate),
    )
  )
}

function Candidate({
  item,
  disabled,
  pin,
  limit,
}: { item: CoverageCandidate; limit: boolean } & Pick<Props, 'disabled' | 'pin'>) {
  return (
    <div className="coverage-file">
      <div>
        <code>{item.path}</code>
        {!item.start ? (
          <small>空文件</small>
        ) : (
          <small>
            L{item.start}
            {item.end > item.start ? '–' + item.end : ''}
          </small>
        )}
        {item.symbol && <code className="coverage-symbol">{item.symbol}</code>}
      </div>
      <div className="coverage-grades">
        <span>
          规划片段 <b className={item.planning}>{grades[item.planning]}</b>
        </span>
        <span>
          固定窗口 <b className={item.reserved}>{grades[item.reserved]}</b>
        </span>
      </div>
      {item.pinned ? (
        <strong className="coverage-fixed">
          <Check size={13} />
          已固定
        </strong>
      ) : !limit && item.can_pin ? (
        <button
          type="button"
          disabled={disabled}
          className="btn"
          aria-label={'固定候选文件 ' + item.path}
          onClick={() => pin(item.path)}
        >
          <Pin size={13} />
          固定文件
        </button>
      ) : (
        <small>{limit ? '固定已达上限' : '无可引用片段'}</small>
      )}
    </div>
  )
}

function Results({
  data,
  disabled,
  pin,
  scope,
}: { data: ContextCoverage } & Pick<Props, 'disabled' | 'pin' | 'scope'>) {
  const limit = (scope.pinned_paths?.length ?? 0) >= 2
  return (
    <section aria-label="上下文盲点" className="coverage-results">
      <h3 role="status">
        识别 {data.items.length} 项{data.omitted > 0 && ' · 另有 ' + data.omitted + ' 项未展示'}
      </h3>
      <p>
        只比较规划片段与固定编辑窗口，不预判模型会读取哪些文件，也不代表模型已收到内容。需求原文仍可能外发。
      </p>
      {!data.items.length ? (
        <p className="coverage-empty">未识别到明确点名。可用反引号标出文件路径或符号名。</p>
      ) : (
        <>
          {limit && <p>已固定 2 个文件。如需更换，请先在「调整外发范围」取消固定。</p>}
          <div className="coverage-items" tabIndex={0} role="group" aria-label="点名明细">
            {data.items.map((item, i) => (
              <article key={i} aria-label={'点名 ' + item.mention}>
                <header>
                  {item.kind === 'path' ? <FileCode2 size={14} /> : <Braces size={14} />}
                  <small>{item.kind === 'path' ? '文件' : '符号'}</small>
                  <code>{item.mention}</code>
                  <strong className={item.state}>{states[item.state]}</strong>
                </header>
                {item.state === 'ambiguous' && (
                  <p>
                    匹配 {item.total} 处
                    {item.total > item.candidates.length
                      ? '，仅展示前 ' + item.candidates.length + ' 处'
                      : ''}
                    。请核对路径与行号。
                  </p>
                )}
                {item.candidates.map((c, index) => (
                  <Candidate key={index} item={c} pin={pin} limit={limit} disabled={disabled} />
                ))}
              </article>
            ))}
          </div>
          <p>固定文件将重置当前预览与授权，不保证完整覆盖或实际修改。</p>
        </>
      )}
    </section>
  )
}

export function CoverageCheck(props: Props) {
  const { disabled, scope, prompt, repo } = props
  const api = useApi()
  const [budget, showBudget] = useState(false)
  const active = useRef<AbortController | null>(null)
  const [state, setState] = useState<{ data?: ContextCoverage; pending?: boolean; error?: string }>({})
  useEffect(
    () => () => {
      active.current?.abort()
      active.current = null
    },
    [],
  )
  async function inspect() {
    if (disabled || active.current) return
    const controller = new AbortController()
    active.current = controller
    setState({ pending: true })
    try {
      const data = await api.coverage(
        {
          repo_id: repo.id,
          prompt,
          context_digest: scope.digest,
          excluded_paths: scope.excluded_paths,
          ...(scope.pinned_paths?.length && { pinned_paths: scope.pinned_paths }),
        },
        controller.signal,
      )
      if (active.current !== controller) return
      setState(
        matches(data, props) ? { data } : { error: '检查结果与当前预览不一致，未显示。请重新检查。' },
      )
    } catch {
      if (active.current === controller) setState({ error: '暂时无法检查，请稍后重试。此项检查可选。' })
    } finally {
      if (active.current === controller) active.current = null
    }
  }
  return (
    <div className="coverage-check">
      <div>
        <button
          type="button"
          className="btn"
          aria-label="检查上下文盲点"
          onClick={inspect}
          disabled={disabled || state.pending}
        >
          {state.pending ? <LoaderCircle className="spin" size={15} /> : <ScanSearch size={15} />}
          {state.pending ? '正在检查…' : '检查上下文盲点'}
        </button>
        <button
          type="button"
          className="btn"
          disabled={disabled}
          aria-expanded={budget}
          onClick={() => showBudget(!budget)}
        >
          <ListOrdered size={15} />
          试算编辑预算
        </button>
      </div>
      <p className="check-options">可选 · 不调用模型。支持反引号点名、常见路径、下划线及驼峰名称。</p>
      {budget && (
        <Feature>
          <Rehearsal {...props} />
        </Feature>
      )}
      {state.error && (
        <p className="warning" role="alert">
          {state.error}
        </p>
      )}
      {state.data && <Results data={state.data} {...props} />}
    </div>
  )
}
