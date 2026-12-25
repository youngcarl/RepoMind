import { useId, useState } from 'react'
import { ReferenceAudit } from './ReferenceAudit'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowUpRight,
  BookOpenText,
  ChevronRight,
  FileCode2,
  FileSearch,
  FlaskConical,
  Layers,
  Pin,
  ScanLine,
  ScrollText,
  ShieldQuestion,
} from 'lucide-react'
import {
  useApi,
  type ChangeEvidence,
  type EvidenceHunk,
  type EvidenceSpan,
  type Ref,
  type Repo,
  type Task,
} from './api'
import { Busy, Dialog, Problem } from './ui'

type Source = Pick<Ref, 'path' | 'start' | 'end'>
type Props = {
  task: Task
  repo: Repo
  patch?: string
  openSource: (source: Source) => void
}
const labels = {
  full: '完整覆盖',
  partial: '部分覆盖',
  none: '未覆盖',
}
const messages = {
  replay: {
    icon: FlaskConical,
    title: '示例回放',
    note: '内置回放，未外发，未调用模型。以下范围来自回放记录。',
  },
  recorded: {
    icon: ScrollText,
    title: '远程登记',
    note: '记录在远程请求发出前登记，不代表服务已收到请求，也不能证明模型使用了这些内容。',
  },
  unavailable: {
    icon: ShieldQuestion,
    title: '记录缺失',
    note: '历史任务没有完整记录，不推断编辑尝试次数或区块覆盖情况。',
  },
}
const natural = (n: number) => Number.isSafeInteger(n) && n >= 0
const digest = (s: string) => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s)
export function validSpan(s: EvidenceSpan) {
  if (!s) return false
  const points = [s.start, s.end, s.start_column, s.end_column]
  return (
    typeof s.path === 'string' &&
    digest(s.sha256) &&
    typeof s.pinned === 'boolean' &&
    natural(s.characters) &&
    (s.characters === 0
      ? points.every((n) => n === 0)
      : points.every((n) => natural(n) && n > 0) &&
        (s.start < s.end || (s.start === s.end && s.start_column <= s.end_column)))
  )
}
function validHunk(h: EvidenceHunk) {
  return (
    !!h &&
    typeof h.path === 'string' &&
    h.index > 0 &&
    [h.index, h.base_start, h.base_lines, h.result_start, h.result_lines, h.removed, h.added].every(
      natural,
    ) &&
    typeof h.insert_only === 'boolean' &&
    Object.hasOwn(labels, h.edit_coverage) &&
    Object.hasOwn(labels, h.retrieval_coverage)
  )
}
function matches(data: ChangeEvidence, { task, repo, patch }: Props) {
  return (
    !!data &&
    data.task_id === task.id &&
    data.mode === task.mode &&
    task.repo_id === repo.id &&
    data.revision === repo.revision &&
    digest(data.patch_sha256) &&
    (!patch || patch === data.patch_sha256) &&
    (!task.review?.patch_sha256 || task.review.patch_sha256 === data.patch_sha256) &&
    (data.reason === null || typeof data.reason === 'string') &&
    natural(data.attempts) &&
    Array.isArray(data.hunks) &&
    data.hunks.every(validHunk) &&
    Array.isArray(data.windows) &&
    data.windows.every(validSpan) &&
    Array.isArray(data.retrieval) &&
    data.retrieval.every(validSpan) &&
    (data.status === 'unavailable' || data.status === (data.mode === 'demo' ? 'replay' : 'recorded'))
  )
}

function range(start: number, lines: number) {
  if (lines === 0) return start ? 'L' + start + ' 后' : '文件开头'
  return 'L' + start + (lines > 1 ? '–' + (start + lines - 1) : '')
}
function spanRange(s: EvidenceSpan) {
  return s.characters
    ? 'L' + s.start + ':' + s.start_column + ' – L' + s.end + ':' + s.end_column
    : '空文件'
}

function sourceLink(repo: Repo, openSource: Props['openSource']) {
  const sourcePaths = new Set(repo.files.map((file) => file.path))
  function source(source: Source, label: string) {
    if (!sourcePaths.has(source.path)) return <small>无基线原文</small>
    return (
      <button
        type="button"
        className="link"
        aria-label={'查看原文 ' + source.path + ' ' + label}
        onClick={() => openSource(source)}
      >
        查看原文
        <ArrowUpRight size={13} />
      </button>
    )
  }
  return source
}
export function EvidenceRanges({
  name,
  repo,
  openSource,
  spans,
}: {
  name: '编辑窗口' | '规划检索' | '修正窗口'
  repo: Repo
  openSource: Props['openSource']
  spans: EvidenceSpan[]
}) {
  const Symbol = name === '规划检索' ? FileSearch : ScanLine
  const source = sourceLink(repo, openSource)
  return (
    <section aria-label={name}>
      <h3>
        <Symbol size={16} />
        {name}
        <small>{spans.length} 段</small>
      </h3>
      <p>
        {name === '规划检索'
          ? '规划阶段检索的原文片段'
          : name === '修正窗口'
            ? '修正阶段的原文范围'
            : '编辑阶段的原文范围'}
        ，以行:列标记，首尾字符均包含。
        {spans.some((s) => s.pinned) && '固定表示发起人指定关注该文件。'}
      </p>
      {spans.length ? (
        <div className="ev-list">
          {spans.map((s, index) => (
            <div key={index} className="ev-span">
              <div className="ev-line">
                <FileCode2 size={14} />
                <code>{s.path}</code>
                {s.pinned && (
                  <b className="ev-pin">
                    <Pin size={12} />
                    固定
                  </b>
                )}
                {source({ path: s.path, start: s.start, end: s.end }, spanRange(s))}
              </div>
              <div className="ev-info">
                <code>{spanRange(s)}</code>
                <span>{s.characters.toLocaleString('zh-CN')} 字符</span>
                <details>
                  <summary>
                    SHA-256 <code>{s.sha256.slice(0, 10)}</code>
                    <ChevronRight className="chevron" size={13} />
                  </summary>
                  <code>{s.sha256}</code>
                </details>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <p className="ev-empty">暂无{name}记录。</p>
      )}
    </section>
  )
}
function EvidenceReport({
  data,
  repo,
  prompt,
  openSource,
}: {
  data: ChangeEvidence
  prompt: string
  repo: Repo
  openSource: Props['openSource']
}) {
  const { icon: Icon, title, note } = messages[data.status]
  const available = data.status !== 'unavailable'
  const hunkId = useId()
  const source = sourceLink(repo, openSource)
  return (
    <div className="evidence">
      <div className={'ev-origin ' + data.status}>
        <div>
          <strong role="status">
            <Icon size={16} />
            {title}
          </strong>
          {available && <span>编辑尝试 {data.attempts} 次 · 不含规划</span>}
        </div>
        <p>{note}</p>
        {data.reason && <p>{data.reason}</p>}
      </div>
      <details className="ev-hash">
        <summary>
          完整摘要
          <ChevronRight className="chevron" size={14} />
          <span>
            补丁 <code>{data.patch_sha256.slice(0, 12)}</code>
          </span>
        </summary>
        <p>
          基线版本 <code>{data.revision}</code>
        </p>
        <p>
          补丁 SHA-256 <code>{data.patch_sha256}</code>
        </p>
      </details>
      {available && (
        <>
          <ReferenceAudit
            key={data.task_id + ':' + data.patch_sha256}
            evidence={data}
            repo={repo}
            prompt={prompt}
            openSource={openSource}
            locate={(index) => {
              const target = document.getElementById(hunkId + '-' + index)
              target?.focus({ preventScroll: true })
              target?.scrollIntoView?.({ block: 'center' })
            }}
          />
          <section aria-label="区块覆盖">
            <h3>
              <Layers size={16} />
              区块覆盖<small>{data.hunks.length} 个区块</small>
            </h3>
            <p>按被删除的原文整行或纯插入位置计算，不计区块中未改动的上下文。覆盖不代表修改正确。</p>
            {data.hunks.length ? (
              <div className="ev-list">
                {data.hunks.map((h, i) => {
                  const start = h.base_start
                  return (
                    <div className="ev-hunk" id={hunkId + '-' + i} tabIndex={-1} key={i}>
                      <div className="ev-line">
                        <FileCode2 size={14} />
                        <code>{h.path}</code>
                        <small>区块 {h.index}</small>
                        {source(
                          { path: h.path, start, end: start + Math.max(0, h.base_lines - 1) },
                          '区块 ' + h.index,
                        )}
                      </div>
                      <div className="ev-ranges">
                        <span>原文 {range(start, h.base_lines)}</span>
                        <span>变更后 {range(h.result_start, h.result_lines)}</span>
                        <span className="ev-delta">
                          <b>+{h.added}</b> <b>−{h.removed}</b>
                        </span>
                        {h.insert_only && <span>纯插入</span>}
                      </div>
                      <div className="ev-tags">
                        <span>
                          编辑窗口 <b className={h.edit_coverage}>{labels[h.edit_coverage]}</b>
                        </span>
                        <span>
                          规划检索 <b className={h.retrieval_coverage}>{labels[h.retrieval_coverage]}</b>
                        </span>
                      </div>
                    </div>
                  )
                })}
              </div>
            ) : (
              <p className="ev-empty">暂无区块记录。</p>
            )}
          </section>
          <EvidenceRanges name="编辑窗口" repo={repo} openSource={openSource} spans={data.windows} />
          <EvidenceRanges name="规划检索" repo={repo} openSource={openSource} spans={data.retrieval} />
        </>
      )}
    </div>
  )
}

function EvidenceDialog({ close, ...props }: Props & { close: () => void }) {
  const api = useApi()
  const { task, repo } = props
  // The discussion digest may arrive after the dialog opens. Check it on
  // render without re-requesting the report or retaining a stale result.
  const query = useQuery({
    queryKey: ['evidence', task.id, task.status, task.mode, repo.id, repo.revision],
    queryFn: ({ signal }) => api.evidence(task.id, signal),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  return (
    <Dialog title="变更依据" large close={close}>
      {query.isPending || query.isFetching ? (
        <Busy label="正在读取变更依据" />
      ) : query.error || !matches(query.data, props) ? (
        <Problem
          error={
            query.error ??
            new Error('变更依据与当前任务、快照或补丁不符，或记录格式异常。请刷新后重试。')
          }
          retry={() => query.refetch()}
        />
      ) : (
        <EvidenceReport
          data={query.data}
          repo={repo}
          prompt={task.prompt}
          openSource={(source) => {
            close()
            props.openSource(source)
          }}
        />
      )}
    </Dialog>
  )
}
function Launch(props: Props) {
  const [openDiff, setOpenDiff] = useState<string>()
  return (
    <>
      <button
        type="button"
        className="ev-open"
        aria-haspopup="dialog"
        onClick={() => setOpenDiff(props.task.diff)}
      >
        <BookOpenText size={15} />
        变更依据
      </button>
      {openDiff === props.task.diff && (
        <EvidenceDialog {...props} close={() => setOpenDiff(undefined)} />
      )}
    </>
  )
}
export function EvidenceButton(props: Props) {
  const { task, repo } = props
  return task.diff ? (
    <Launch key={JSON.stringify([task.id, task.status, task.mode, repo.id, repo.revision])} {...props} />
  ) : null
}
