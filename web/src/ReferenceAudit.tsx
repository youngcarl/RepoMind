import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowUpRight, Braces, ChevronUp, FileCode2, ListChecks, Pin, LoaderCircle } from 'lucide-react'
import {
  useApi,
  type ChangeEvidence,
  type ReferenceCandidate,
  type TaskReferences,
  type Repo,
  type Ref,
} from './api'
import { Problem } from './ui'

type Props = {
  evidence: ChangeEvidence
  repo: Repo
  prompt: string
  locate: (index: number) => void
  openSource: (source: Pick<Ref, 'path' | 'start' | 'end'>) => void
}
const stages = { planning: '规划', edit: '编辑', repair: '修正' }
const grades = { full: '完整覆盖', partial: '部分覆盖', none: '未覆盖' }
const states = { missing: '允许范围内未找到', ambiguous: '存在歧义', unique: '唯一匹配' }
const natural = (n: number) => Number.isSafeInteger(n) && n >= 0
function matches(data: TaskReferences, { evidence, repo, prompt }: Props) {
  if (
    !data ||
    data.task_id !== evidence.task_id ||
    data.mode !== evidence.mode ||
    data.revision !== repo.revision ||
    data.revision !== evidence.revision ||
    data.patch_sha256 !== evidence.patch_sha256 ||
    !Array.isArray(data.stages) ||
    !Array.isArray(data.items) ||
    !natural(data.omitted) ||
    !(data.reason === null || typeof data.reason === 'string')
  )
    return false
  const steps = data.stages
  if (data.status === 'unavailable') return !steps.length && !data.items.length
  if (
    data.status !== evidence.status ||
    steps.length < 2 ||
    steps.length > 3 ||
    steps.length !== (data.status === 'replay' ? 2 : evidence.attempts + 1)
  )
    return false
  if (
    !steps.every(
      (step, i) =>
        step &&
        step.stage === ['planning', 'edit', 'repair'][i] &&
        natural(step.seq) &&
        step.seq > 0 &&
        (!i || (data.status === 'replay' ? step.seq === steps[0].seq : step.seq > steps[i - 1].seq)),
    )
  )
    return false
  const files = new Set(repo.files.map((f) => f.path))
  const hunks = new Map<string, Set<number>>()
  for (const h of evidence.hunks) {
    if (!hunks.has(h.path)) hunks.set(h.path, new Set())
    hunks.get(h.path)!.add(h.index)
  }
  function candidate(c: ReferenceCandidate) {
    return (
      !!c &&
      files.has(c.path) &&
      (c.symbol === null || typeof c.symbol === 'string') &&
      typeof c.pinned === 'boolean' &&
      natural(c.start) &&
      natural(c.end) &&
      c.end >= c.start &&
      (c.start > 0 || c.end === 0) &&
      Array.isArray(c.coverage) &&
      c.coverage.length === steps.length &&
      c.coverage.every((value) => Object.hasOwn(grades, value)) &&
      Array.isArray(c.hunks) &&
      new Set(c.hunks).size === c.hunks.length &&
      c.hunks.every((index) => hunks.get(c.path)?.has(index))
    )
  }
  return (
    data.items.length <= 16 &&
    data.items.every(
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

function Item({
  candidate,
  steps,
  evidence,
  openSource,
  locate,
}: { candidate: ReferenceCandidate; steps: TaskReferences['stages'] } & Pick<
  Props,
  'evidence' | 'openSource' | 'locate'
>) {
  const { path, symbol, start, end, pinned, coverage, hunks } = candidate
  const range = start ? 'L' + start + (end > start ? '–' + end : '') : '空文件'
  return (
    <div className="ref-candidate">
      <div className="ev-line">
        <code>{path}</code>
        {pinned && (
          <b className="ev-pin">
            <Pin size={12} />
            固定
          </b>
        )}
        {/* 0/0 is the source viewer's open-file sentinel, never a line anchor. */}
        <button
          type="button"
          className="link"
          aria-label={'查看原文 ' + path + ' ' + range}
          onClick={() => openSource({ path, start, end })}
        >
          查看原文
          <ArrowUpRight size={13} />
        </button>
      </div>
      <div className="ref-range">
        {symbol && <code>{symbol}</code>}
        <small>{range}</small>
      </div>
      <div className="ref-stages ev-tags">
        {steps.map((step, index) => (
          <span key={step.stage}>
            <small>
              {stages[step.stage]} #{step.seq}
            </small>
            <b className={coverage[index]}>{grades[coverage[index]]}</b>
          </span>
        ))}
      </div>
      <div className="ref-hunks">
        {hunks.length ? (
          <>
            <span>涉及区块</span>
            {hunks.map((n) => (
              <button
                key={n}
                type="button"
                className="link"
                aria-label={'定位区块 ' + path + ' #' + n}
                onClick={() => locate(evidence.hunks.findIndex((h) => h.path === path && h.index === n))}
              >
                #{n}
              </button>
            ))}
          </>
        ) : (
          <span>未涉及变更</span>
        )}
      </div>
    </div>
  )
}

function Results({ data, props }: { data: TaskReferences; props: Props }) {
  return (
    <section aria-label="需求核对" className="ref-results">
      <h3>
        <ListChecks size={16} />
        需求核对
        {data.status !== 'unavailable' && (
          <small>
            识别 {data.items.length} 项{data.omitted > 0 && ' · 另有 ' + data.omitted + ' 项未展示'}
          </small>
        )}
      </h3>
      {data.status === 'unavailable' ? (
        <p className="ev-empty">缺少引用记录，无法核对。{data.reason}</p>
      ) : (
        <>
          <p>
            {data.status === 'replay' ? '示例回放未外发。' : '请求登记不等于送达。'}
            按事件序号列出各阶段的原文覆盖，覆盖或改动都不代表需求已完成。
          </p>
          {data.items.length ? (
            <>
              <div
                className="coverage-items ref-items"
                tabIndex={0}
                role="group"
                aria-label="需求引用明细"
              >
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
                        ，请核对具体位置。
                      </p>
                    )}
                    {item.candidates.map((c, j) => (
                      <Item key={j} candidate={c} steps={data.stages} {...props} />
                    ))}
                  </article>
                ))}
              </div>
              <p>涉及区块只计实际删除、替换或范围内插入；点名文件时计入该文件的全部插入。</p>
            </>
          ) : (
            <p className="ev-empty">未识别到明确点名的文件或符号。</p>
          )}
        </>
      )}
    </section>
  )
}

export function ReferenceAudit(props: Props) {
  const api = useApi()
  const [show, setShow] = useState(false)
  const id = useId()
  const { evidence } = props
  // Never prefetch references or automatically repeat the user's inspection.
  const query = useQuery({
    queryKey: [
      'task-references',
      evidence.task_id,
      evidence.mode,
      evidence.revision,
      evidence.patch_sha256,
    ],
    queryFn: ({ signal }) => api.references(evidence.task_id, signal),
    enabled: false,
    gcTime: 0,
    retry: false,
  })
  const pending = query.isFetching
  const visible = show && !pending && !query.error && query.data && matches(query.data, props)
  function load() {
    setShow(true)
    void query.refetch({ cancelRefetch: false })
  }
  return (
    <div className="ref-audit">
      <button
        type="button"
        className="btn"
        disabled={pending}
        aria-expanded={!!visible}
        aria-controls={show ? id : undefined}
        onClick={() => (visible ? setShow(false) : load())}
      >
        {pending ? (
          <LoaderCircle size={15} className="spin" />
        ) : visible ? (
          <ChevronUp size={15} />
        ) : (
          <ListChecks size={15} />
        )}
        {pending ? '正在核对…' : visible ? '收起需求核对' : '核对需求引用'}
      </button>
      {show && (
        <div id={id} aria-live="polite">
          {!pending &&
            (visible && query.data ? (
              <Results data={query.data} props={props} />
            ) : (
              <Problem
                error={
                  query.error
                    ? new Error('读取需求引用失败，请稍后重试。')
                    : new Error('需求引用与当前任务、快照或补丁不符，或记录格式异常。')
                }
                retry={load}
              />
            ))}
        </div>
      )}
    </div>
  )
}
