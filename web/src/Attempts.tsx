import { useState, useId } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, ListChecks, ScrollText, ShieldQuestion } from 'lucide-react'
import { useApi, type Task, type Repo, type TaskEvent, type AttemptReceipt, type Ref } from './api'
import { Busy, Dialog, Problem } from './ui'
import { EvidenceRanges, validSpan } from './Evidence'

type Props = {
  task: Task
  repo: Repo
  events?: TaskEvent[]
  waiting: boolean
  openSource: (source: Pick<Ref, 'path' | 'start' | 'end'>) => void
}
const stages = ['planning', 'edit', 'repair'] as const
const labels = { planning: '规划', edit: '编辑', repair: '修正' }
const ranges = { planning: '规划检索', edit: '编辑窗口', repair: '修正窗口' } as const
const terminal = new Set(['failed', 'cancelled', 'pending_review', 'approved', 'rejected'])
const digest = (v: unknown) => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v)

export function matchesAttempts(
  data: AttemptReceipt,
  { task, repo, events }: Pick<Props, 'task' | 'repo' | 'events'>,
) {
  const calls = task.usage.calls
  if (
    !data ||
    task.mode !== 'remote' ||
    !terminal.has(task.status) ||
    data.task_id !== task.id ||
    data.repo_id !== repo.id ||
    task.repo_id !== repo.id ||
    data.revision !== repo.revision ||
    data.context_digest !== (task.context_digest ?? null) ||
    (data.context_digest !== null && !digest(data.context_digest)) ||
    !Number.isSafeInteger(calls) ||
    calls < 0 ||
    !Array.isArray(data.attempts)
  )
    return false
  const model = events?.filter((event) => event.kind === 'model')
  if (data.status === 'unavailable') return calls > 0 && data.attempts.length === 0
  if (model && model.length !== calls) return false
  if (data.status === 'none') return calls === 0 && data.attempts.length === 0
  if (
    data.status !== 'recorded' ||
    !digest(data.context_digest) ||
    calls < 1 ||
    calls > stages.length ||
    data.attempts.length !== calls
  )
    return false
  const files = new Map(repo.files.map((f) => [f.path, f.lines]))
  return data.attempts.every((a, i) => {
    if (
      !a ||
      a.stage !== stages[i] ||
      !Number.isSafeInteger(a.seq) ||
      a.seq < 1 ||
      (i > 0 && a.seq <= data.attempts[i - 1].seq) ||
      (model && model[i].seq !== a.seq) ||
      !Array.isArray(a.spans) ||
      a.spans.length > (a.stage === 'planning' ? 8 : 6)
    )
      return false
    let characters = 0
    return a.spans.every((s) => {
      if (!validSpan(s)) return false
      const lines = files.get(s.path)
      if (lines === undefined || s.end > lines) return false
      characters += s.characters
      if (a.stage !== 'planning' && (s.characters > 11000 || characters > 26000)) return false
      if (!s.characters) return lines === 0
      return s.start === s.end
        ? s.end_column - s.start_column + 1 === s.characters
        : s.characters >= s.end - s.start + s.end_column
    })
  })
}

function Receipt({
  data,
  repo,
  openSource,
}: {
  data: AttemptReceipt
  repo: Repo
  openSource: Props['openSource']
}) {
  const [index, select] = useState(0)
  const current = data.attempts[index]
  const recorded = data.status === 'recorded'
  const lost = data.status === 'unavailable'
  const Icon = lost ? ShieldQuestion : ScrollText
  return (
    <div className="evidence request-ranges">
      <div className={'ev-origin ' + data.status}>
        <div>
          <strong role="status">
            <Icon size={16} />
            {recorded ? '远程登记' : lost ? '记录缺失' : '未登记请求'}
          </strong>
          {recorded && <span>{data.attempts.length} 次登记</span>}
        </div>
        <p>
          {recorded
            ? '仅列出请求前登记的源码范围。登记不代表送达或计费，也不能证明模型使用了这些内容。'
            : lost
              ? '此历史任务没有完整回执，无法还原请求范围。缺少记录不代表未发出请求。'
              : '本次任务没有登记模型请求，无可核对的源码范围。'}
        </p>
      </div>
      <details className="ev-hash">
        <summary>
          <ChevronRight size={14} className="chevron" />
          完整摘要
          <span>
            基线 <code>{data.revision.slice(0, 10)}</code>
          </span>
        </summary>
        <p>
          基线版本 <code>{data.revision}</code>
        </p>
        {data.context_digest && (
          <p>
            上下文摘要 <code>{data.context_digest}</code>
          </p>
        )}
      </details>
      {recorded && (
        <>
          <div className="attempt-pick" role="group" aria-label="请求阶段">
            {data.attempts.map(({ seq, stage }, i) => (
              <button
                type="button"
                key={seq}
                aria-label={labels[stage]}
                aria-pressed={index === i}
                onClick={() => select(i)}
              >
                <strong>{labels[stage]}</strong>
                <small>事件 #{seq}</small>
              </button>
            ))}
          </div>
          <EvidenceRanges
            key={current.seq}
            name={ranges[current.stage]}
            repo={repo}
            spans={current.spans}
            openSource={openSource}
          />
        </>
      )}
    </div>
  )
}

function ReceiptDialog({ close, ...props }: Props & { close: () => void }) {
  const api = useApi()
  const instance = useId()
  const { task, repo, waiting, openSource } = props
  const q = useQuery({
    queryKey: ['attempt-receipt', task.id, repo.id, repo.revision, instance],
    queryFn: ({ signal }) => api.attempts(task.id, signal),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  })
  return (
    <Dialog title="请求范围" large close={close}>
      {waiting || q.isFetching || q.isPending ? (
        <Busy label="正在核对请求范围" />
      ) : q.error || !matchesAttempts(q.data, props) ? (
        <Problem
          error={q.error ?? new Error('请求范围与任务、快照或运行轨迹不一致，请刷新后重试。')}
          retry={() => q.refetch()}
        />
      ) : (
        <Receipt
          data={q.data}
          repo={repo}
          openSource={(source) => {
            close()
            openSource(source)
          }}
        />
      )}
    </Dialog>
  )
}

function Launch(props: Props) {
  const [open, show] = useState(false)
  return (
    <>
      <button
        className="ev-open attempts-trigger"
        type="button"
        aria-haspopup="dialog"
        onClick={() => show(true)}
      >
        <ListChecks size={15} />
        核对请求范围
      </button>
      {open && <ReceiptDialog {...props} close={() => show(false)} />}
    </>
  )
}

export function AttemptButton(props: Props) {
  const { task, repo } = props
  if (task.mode !== 'remote' || !terminal.has(task.status)) return null
  return (
    <Launch
      key={JSON.stringify([
        task.id,
        task.status,
        task.repo_id,
        task.context_digest,
        task.usage.calls,
        repo.id,
        repo.revision,
      ])}
      {...props}
    />
  )
}
