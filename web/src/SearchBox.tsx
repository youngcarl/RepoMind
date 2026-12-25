import { createPortal } from 'react-dom'
import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  FileCode2,
  Fingerprint,
  Network,
  ScanSearch,
  Search,
} from 'lucide-react'
import {
  useApi,
  type Ref,
  type Repo,
  type Explained,
  type SearchDiagnostics,
  type MatchField,
  type RetrievalMode,
  type IdentifierAlignment,
} from './api'
import { Busy, Dialog, Problem, refLabel } from './ui'

type Open = (ref: Pick<Ref, 'path' | 'start' | 'end'>) => void
const modes: Record<RetrievalMode, { label: string; description: string }> = {
  full: { label: '完整检索', description: '结合正文、符号、路径和依赖关系，使用词典扩展查询。' },
  lexical: { label: '关闭图扩展', description: '保留词典和字段权重，不使用文件间依赖关系。' },
  body: { label: '仅正文', description: '只按正文 BM25 排序，数字降权，不做词典扩展或字段加权。' },
  identifier: {
    label: '标识符增强',
    description:
      '实验算法：在完整检索上增加符号或路径匹配分。仅用于诊断，不影响普通搜索、模型上下文或审批。',
  },
}
const modeKeys = Object.keys(modes) as RetrievalMode[]
const fieldNames: Record<MatchField, string> = { body: '正文', symbol: '符号', path: '路径' }
const formatScore = new Intl.NumberFormat('en-US', { maximumSignificantDigits: 5, useGrouping: false })
const score = (n: number) => formatScore.format(n)

const ruleNames: Record<IdentifierAlignment['rule'], string> = {
  compact: '忽略分隔符',
  initials: '首字母',
  typo: '单处拼写差异',
  suffix: '路径后缀',
}

function validScore(n: unknown): n is number {
  return typeof n === 'number' && Number.isFinite(n) && n >= 0
}
function validIdentifier(hit: Explained) {
  if (!hit || !validScore(hit.identifier) || ![hit.direct, hit.graph, hit.score].every(validScore))
    return false
  const sum = hit.direct + hit.graph + hit.identifier
  if (Math.abs(sum - hit.score) > 1e-9 * Math.max(1, hit.score)) return false
  const a = hit.alignment
  if (a === null) return hit.identifier === 0
  return (
    !!a &&
    typeof a.query === 'string' &&
    typeof a.target === 'string' &&
    (a.field === 'symbol' || a.field === 'path') &&
    Object.hasOwn(ruleNames, a.rule) &&
    hit.identifier === a.contribution
  )
}
function checked(data: SearchDiagnostics, mode: RetrievalMode) {
  if (
    data?.mode !== mode ||
    !Array.isArray(data.results) ||
    (mode === 'identifier' && !data.results.every(validIdentifier))
  )
    throw new Error('检索模式或评分明细不一致，请重试。')
  return data
}

function Alignment({ hit }: { hit: Explained }) {
  const a = hit.alignment
  if (!a) return <p>未匹配标识符，本项不加分。</p>
  return (
    <section className="identifier-proof" aria-label={'标识符匹配 #' + hit.rank}>
      <header>
        <strong>
          <Fingerprint size={15} />
          最佳匹配
        </strong>
        <span>{ruleNames[a.rule]}</span>
        <b title={String(a.contribution)}>贡献 +{score(a.contribution)}</b>
      </header>
      <dl>
        <dt>查询</dt>
        <dd>
          <code>{a.query}</code>
        </dd>
        <dt>{fieldNames[a.field]}</dt>
        <dd>
          <code>{a.target}</code>
        </dd>
      </dl>
      <p>仅取最佳匹配的贡献。标识符加分不沿依赖关系传播。</p>
    </section>
  )
}
function Breakdown({ hit, open, enhanced }: { hit: Explained; open: Open; enhanced: boolean }) {
  const via = hit.via
  const root = via && (
    <button
      className="link"
      aria-label={'查看依赖来源 ' + via.path}
      onClick={() => open({ path: via.path, start: 0, end: 0 })}
    >
      {via.path}
      <ArrowUpRight size={13} />
    </button>
  )
  const current = <span>{hit.path}</span>
  const bonus = enhanced ? (hit.identifier ?? 0) : 0
  const total = hit.direct + hit.graph + bonus
  return (
    <section className="search-proof" id={'score-' + hit.rank} aria-label={'评分依据 #' + hit.rank}>
      <header>
        <span>
          总分排名 <b>#{hit.raw_rank}</b> → 文件多样化后 <b>#{hit.rank}</b>
        </span>
        <small>分数不是概率</small>
      </header>
      <div className={'score-equation' + (enhanced ? ' has-identifier' : '')}>
        <span>
          直接分 <b title={String(hit.direct)}>{score(hit.direct)}</b>
        </span>
        <span>
          <i>+</i> 依赖加分 <b title={String(hit.graph)}>{score(hit.graph)}</b>
        </span>
        {enhanced && (
          <span className="identifier-points">
            <i>+</i> 标识符加分 <b title={String(bonus)}>{score(bonus)}</b>
          </span>
        )}
        <span>
          <i>=</i> 总分 <b title={String(hit.score)}>{score(hit.score)}</b>
        </span>
      </div>
      <div className="score-bar" aria-hidden="true">
        <span style={{ flexGrow: total ? hit.direct / total : 0 }} />
        <span style={{ flexGrow: total ? hit.graph / total : 0 }} />
        {enhanced && <span className="identifier-bar" style={{ flexGrow: total ? bonus / total : 0 }} />}
      </div>
      {enhanced && <Alignment hit={hit} />}
      {via && (
        <div className="search-via">
          <strong>
            <Network size={14} />
            {via.direction === 'imports' ? '来源文件导入本文件' : '本文件导入来源文件'}
          </strong>
          <div>
            {via.direction === 'imports' ? root : current}
            <ArrowRight size={14} aria-label="导入" />
            {via.direction === 'imports' ? current : root}
          </div>
        </div>
      )}
      {hit.terms.length > 0 && (
        <table aria-label="检索词贡献">
          <thead>
            <tr>
              <th scope="col">检索词</th>
              <th scope="col">匹配字段</th>
              <th scope="col">折扣前贡献</th>
            </tr>
          </thead>
          <tbody>
            {hit.terms.map((t, i) => (
              <tr key={i}>
                <th scope="row">
                  <code>{t.term}</code>
                  {t.expanded && <small>词典扩展</small>}
                </th>
                <td>{t.fields.map((f) => fieldNames[f]).join('、') || '—'}</td>
                <td>{score(t.contribution)}</td>
              </tr>
            ))}
            {hit.omitted > 0 && (
              <tr>
                <th scope="row" colSpan={2}>
                  其余 {hit.omitted} 个词合计
                </th>
                <td>{score(hit.omitted_contribution)}</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      <p>
        直接分系数 × {score(hit.multiplier)}
        {hit.exact ? ' · 精确命中 +6' : ''}
        {hit.terms.some((t) => t.fields.includes('symbol') && t.fields.includes('path')) &&
          ' · 符号和路径同时命中时仅给符号加权'}
      </p>
    </section>
  )
}

function Snippet({ hit }: { hit: Ref }) {
  return (
    <span className="select-text">
      <strong>
        {hit.path}
        {refLabel(hit.start, hit.end)}
      </strong>
      <small className="search-snippet">
        {hit.symbol && hit.symbol + ' · '}
        {hit.snippet.trim().slice(0, 240)}
      </small>
    </span>
  )
}
function DiagnosticResults({ data, open }: { data: SearchDiagnostics; open: Open }) {
  const [expanded, setExpanded] = useState<number>()
  useEffect(() => {
    if (expanded !== undefined)
      document.getElementById('score-' + expanded)?.parentElement?.scrollIntoView?.({ block: 'nearest' })
  }, [expanded])
  return (
    <>
      <div className="retrieval-summary">
        <p role="status">
          共 {data.candidates} 个片段 · 命中 {data.matched} · 展示 {data.results.length}
        </p>
        {data.terms.length > 0 && (
          <details>
            <summary>检索词 · {data.terms.length}</summary>
            <div>
              {data.terms.map((t, i) => (
                <code key={i}>{t}</code>
              ))}
            </div>
          </details>
        )}
      </div>
      {!data.results.length && <p className="empty">没有匹配的片段，请切换模式或尝试其他关键词。</p>}
      {data.results.map((hit) => {
        const show = expanded === hit.rank
        return (
          <div className="diagnostic-hit" key={hit.rank}>
            <button
              data-source
              aria-label={'定位结果 #' + hit.rank}
              aria-describedby={'hit-' + hit.rank}
              title={'定位到 ' + hit.path + refLabel(hit.start, hit.end)}
              onClick={() => open(hit)}
            >
              <span className="search-rank">#{hit.rank}</span>
              <span id={'hit-' + hit.rank}>
                <Snippet hit={hit} />
              </span>
              <ArrowUpRight size={16} />
            </button>
            <div className="search-basis">
              {hit.kinds.map((k) => (
                <small key={k}>{fieldNames[k]}</small>
              ))}
              {hit.exact && <small>精确命中</small>}
              {hit.via && <small className="graph-hit">依赖扩展</small>}
              {data.mode === 'identifier' && hit.alignment && (
                <small className="identifier-hit">标识符 +{score(hit.alignment.contribution)}</small>
              )}
              <button
                aria-expanded={show}
                aria-controls={show ? 'score-' + hit.rank : undefined}
                aria-label={'查看评分 #' + hit.rank}
                onClick={() => setExpanded(show ? undefined : hit.rank)}
              >
                评分 {score(hit.score)}
                <ChevronDown size={14} />
              </button>
            </div>
            {show && <Breakdown hit={hit} open={open} enhanced={data.mode === 'identifier'} />}
          </div>
        )
      })}
    </>
  )
}

export function SearchBox({
  repo,
  close,
  open,
  slot,
}: {
  repo: Repo
  close: () => void
  open: Open
  slot?: HTMLDivElement
}) {
  const api = useApi()
  const [value, setValue] = useState('')
  const [q, setQ] = useState('')
  const [diagnose, setDiagnose] = useState(false)
  const [mode, setMode] = useState<RetrievalMode>('full')
  const [composing, setComposing] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLDivElement>(null)
  useEffect(() => {
    input.current?.focus()
  }, [])
  useEffect(() => {
    if (composing) return
    const timer = setTimeout(() => setQ(value.trim()), 300)
    return () => clearTimeout(timer)
  }, [value, composing])
  // Drop the observer for the previous phrase immediately, even during IME input.
  const query = !composing && q === value.trim() ? q : ''
  const kind = diagnose ? mode : 'default'
  const result = useQuery<Ref[] | SearchDiagnostics>({
    queryKey: ['search', repo.id, kind, query],
    queryFn: ({ signal }) =>
      diagnose
        ? api.diagnose(repo.id, query, mode, signal).then((data) => checked(data, mode))
        : api.search(repo.id, query, signal),
    enabled: !!query,
    refetchOnWindowFocus: false,
  })
  function navigate(e: KeyboardEvent) {
    if (e.nativeEvent.isComposing || composing || !query) return
    const rows = Array.from(list.current?.querySelectorAll<HTMLButtonElement>('[data-source]') ?? [])
    const target = e.target as HTMLElement
    const index = rows.indexOf(target as HTMLButtonElement)
    if (!rows.length) return
    if (index === -1 && target !== input.current) return
    if (target === input.current && e.key === 'Enter') {
      e.preventDefault()
      rows[0].click()
      return
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    e.preventDefault()
    if (e.key === 'ArrowDown') rows[Math.min(index + 1, rows.length - 1)].focus()
    else if (index === 0) input.current?.focus()
    else rows[index === -1 ? rows.length - 1 : index - 1].focus()
  }
  const toggle = (
    <button
      aria-pressed={diagnose}
      className="diagnose-toggle"
      onClick={() => {
        setDiagnose(!diagnose)
        input.current?.focus()
      }}
    >
      <ScanSearch size={15} />
      检索诊断
    </button>
  )
  const content = (
    <>
      <label className="search-input">
        <Search size={18} />
        <input
          ref={input}
          type="search"
          aria-label="搜索代码"
          maxLength={160}
          autoFocus
          value={value}
          aria-description="上下方向键选择结果，按回车定位源码"
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={navigate}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => setComposing(false)}
          placeholder={'在 ' + repo.name + ' 中搜索文件、符号或内容…'}
        />
      </label>
      {diagnose && (
        <div className="diagnose-modes">
          <div role="group" aria-label="检索模式">
            {modeKeys.map((m, i) => (
              <button
                key={m}
                aria-pressed={mode === m}
                onClick={() => setMode(m)}
                onKeyDown={(e) => {
                  const step =
                    e.key === 'ArrowLeft'
                      ? -1
                      : e.key === 'ArrowRight'
                        ? 1
                        : e.key === 'Home'
                          ? -i
                          : e.key === 'End'
                            ? modeKeys.length - 1 - i
                            : undefined
                  if (step === undefined) return
                  e.preventDefault()
                  const next = (i + step + modeKeys.length) % modeKeys.length
                  setMode(modeKeys[next])
                  e.currentTarget.parentElement?.querySelectorAll('button')[next].focus()
                }}
              >
                {modes[m].label}
              </button>
            ))}
          </div>
          <p>
            {modes[mode].description}
            {mode === 'identifier' && (
              <a
                className="identifier-lab"
                href="/identifier-lab.html"
                target="_blank"
                rel="noopener noreferrer"
                aria-label="查看标识符实验报告"
                title="在新标签页查看合成检索对照，不代表模型准确率。"
              >
                查看实验报告
                <ArrowUpRight size={13} aria-hidden="true" />
              </a>
            )}
          </p>
        </div>
      )}
      <div
        ref={list}
        onKeyDown={navigate}
        key={kind + ':' + query}
        className={'select-list search-results' + (diagnose ? ' explained-results' : '')}
      >
        {!value.trim() ? (
          <p className="empty">在仓库中搜索，点击结果定位到源码。</p>
        ) : !query || result.isPending ? (
          <Busy label="正在检索" />
        ) : result.error ? (
          <Problem error={result.error} retry={() => result.refetch()} />
        ) : !Array.isArray(result.data) ? (
          <DiagnosticResults data={result.data} open={open} />
        ) : result.data.length ? (
          result.data.map((hit, i) => (
            <button key={i} data-source onClick={() => open(hit)}>
              <FileCode2 size={17} />
              <Snippet hit={hit} />
              <ChevronRight size={16} />
            </button>
          ))
        ) : (
          <p className="empty">没有匹配的结果，请尝试其他关键词。</p>
        )}
      </div>
    </>
  )
  return slot ? (
    <>
      {createPortal(toggle, slot)}
      {content}
    </>
  ) : (
    <Dialog title="搜索代码" close={close} large tools={toggle}>
      {content}
    </Dialog>
  )
}
