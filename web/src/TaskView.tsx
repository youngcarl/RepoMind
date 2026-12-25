import { lazy, useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  Braces,
  CalendarClock,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleX,
  CornerUpLeft,
  Cloud,
  FileCode2,
  Files,
  FileSearch,
  FlaskConical,
  GitCommitHorizontal,
  GitPullRequest,
  GitCompareArrows,
  Layers,
  Lightbulb,
  ListChecks,
  MessageSquareText,
  RefreshCw,
  Network,
  ShieldCheck,
  ShieldEllipsis,
  Sparkles,
  UserRound,
} from 'lucide-react'
import { useApi, type Ref, type Repo, type Task, type TaskEvent, type Session } from './api'
import {
  TaskActions,
  TaskDiagnosis,
  providerStop,
  budgetStop,
  canRescope,
  type TaskAction,
} from './TaskLifecycle'
import { Feature } from './Feature'
import { Dialog, Busy, DownloadButton, Problem, Status, isWorking, refLabel, stamp, titleOf } from './ui'
import { Counts, DiffFile } from './Code'
import { parseDiff } from './diff'
import { ImpactView } from './ImpactView'
import { RevisionComparison } from './Revision'
import { ProofButton } from './IntakeProof'
import { EvidenceButton } from './Evidence'
import { AttemptButton } from './Attempts'
import { ProposalDependencies } from './ProposalDependencies'
import { TransplantDialog } from './Transplant'
import { useDiscussion } from './Discussion'
import { SnapshotCard, type SnapshotNav } from './Snapshots'
import { VerifyHandoff } from './VerifyHandoff'

const PolicyReview = lazy(() => import('./PolicyReview'))
const tabs = [
  ['diff', '代码变更', GitPullRequest],
  ['plan', '执行计划', ListChecks],
  ['refs', '代码上下文', Layers],
  ['events', '运行轨迹', Activity],
  ['impact', '影响分析', Network],
] as const
export type Tab = (typeof tabs)[number][0]
type SourceLink = (ref: Pick<Ref, 'path' | 'start' | 'end'>) => void

function Summary({ task }: { task: Task }) {
  return (
    <section className="panel insight">
      <h3>
        <Sparkles size={17} />
        {task.mode === 'external' ? '导入摘要' : 'Agent 摘要'}
      </h3>
      <p>{task.summary || (isWorking(task) ? '任务执行中，完成后生成摘要。' : '暂无摘要')}</p>
    </section>
  )
}

const hasPriorChecks = (task: Task) =>
  task.checks.length > 0 && (providerStop(task) ?? budgetStop(task))?.stage === 'repair'

function Checks({ task }: { task: Task }) {
  const earlier = hasPriorChecks(task)
  const success = task.checks.filter((c) => c.status === 'passed').length
  return (
    <section className="panel checks">
      <header>
        <h3>
          <ShieldCheck size={17} />
          {earlier ? '修正前检查' : '验证结果'}
        </h3>
        {!!task.checks.length && (
          <small className={success === task.checks.length ? 'pass' : 'muted'}>
            {success} / {task.checks.length} 通过
          </small>
        )}
      </header>
      {earlier && <p className="earlier-checks">以下记录来自修正前的提案，并非本次修正的验证结果。</p>}
      {task.checks.length ? (
        task.checks.map((check, index) => {
          const Icon = { passed: CircleCheck, failed: CircleX, skipped: CircleDashed }[check.status]
          return (
            <details key={index} className={'check ' + check.status}>
              <summary>
                <Icon size={16} />
                <span>{check.name}</span>
                <small>{{ passed: '通过', failed: '失败', skipped: '跳过' }[check.status]}</small>
                <ChevronRight className="chevron" size={14} />
              </summary>
              <pre>{check.detail || '无附加信息'}</pre>
            </details>
          )
        })
      ) : (
        <p className="muted">尚无验证记录</p>
      )}
    </section>
  )
}

function References({
  refs,
  openSource,
  showAll,
}: {
  refs: Ref[]
  openSource: SourceLink
  showAll: () => void
}) {
  if (!refs.length) return null
  return (
    <section className="panel refs">
      <header>
        <h3>
          <FileSearch size={16} />
          关联源码
        </h3>
        <button className="link" onClick={showAll}>
          查看全部
          <ArrowRight size={13} />
        </button>
      </header>
      {refs.slice(0, 4).map((ref, i) => (
        <button onClick={() => openSource(ref)} key={i} title={ref.path + refLabel(ref.start, ref.end)}>
          <FileCode2 size={15} />
          <span className="ellipsis">{ref.path}</span>
          <code>{refLabel(ref.start, ref.end)}</code>
        </button>
      ))}
    </section>
  )
}

function Events({ task, repo, openSource }: { task: Task; repo: Repo; openSource: SourceLink }) {
  const api = useApi()
  const client = useQueryClient()
  const [polling, setPolling] = useState(false)
  const active = isWorking(task)
  const queryKey = useMemo(() => ['events', task.id, task.status], [task.id, task.status])
  const events = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.events(task.id, signal),
    refetchInterval: active && polling ? 1800 : false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  useEffect(() => {
    if (!active || polling || events.isPending) return
    const abort = new AbortController()
    const after = client.getQueryData<TaskEvent[]>(queryKey)?.at(-1)?.seq || 0
    // Only the visible timeline owns a stream. Teardown aborts fetch on tab or identity change.
    async function connect() {
      try {
        // StrictMode replays mounting effects; defer opening until that check settles.
        await Promise.resolve()
        if (abort.signal.aborted) return
        await api.stream(task.id, after, abort.signal, (item) => {
          if (!abort.signal.aborted)
            client.setQueryData<TaskEvent[]>(queryKey, (items = []) => [...items, item])
        })
      } catch {
        // Proxy buffering, connection loss or a cursor gap: resync via the full event log.
      } finally {
        if (!abort.signal.aborted) {
          setPolling(true)
          void client.invalidateQueries({ queryKey: ['task', task.repo_id, task.id] })
          void client.invalidateQueries({ queryKey })
        }
      }
    }
    void connect()
    return () => abort.abort()
  }, [active, polling, events.isPending, queryKey, client, api, task.id, task.repo_id])
  return (
    <>
      <div className="panel usage">
        <h3>
          <Braces size={17} />
          {task.mode === 'external'
            ? '外部补丁 · 未向模型发送'
            : task.mode === 'demo'
              ? '示例回放 · 不调用模型'
              : task.model || '远程模型'}
        </h3>
        <span>
          {task.usage.calls} 次{task.mode === 'remote' ? '登记' : ''}调用
        </span>
        {task.mode === 'remote' && task.usage.calls > 0 && task.usage.reported_calls != null && (
          <span>
            完整回报 {task.usage.reported_calls}/{task.usage.calls}
          </span>
        )}
        {task.mode === 'external' ? (
          <span>不含外部工具的用量与上下文</span>
        ) : task.mode === 'remote' && !task.usage.reported_calls ? (
          <span>{task.usage.calls ? '用量未知' : '尚无调用用量'}</span>
        ) : (
          <>
            <span>输入 {task.usage.input_tokens} tokens</span>
            <span>输出 {task.usage.output_tokens} tokens</span>
          </>
        )}
        {task.mode === 'remote' &&
          !!task.usage.reported_calls &&
          task.usage.reported_calls < task.usage.calls && <small>仅汇总完整回报的调用</small>}
        <AttemptButton
          task={task}
          repo={repo}
          events={events.data}
          waiting={events.isPending}
          openSource={openSource}
        />
        {!active && (
          <button
            className="link"
            aria-label="刷新轨迹"
            title="刷新轨迹"
            disabled={events.isFetching}
            onClick={() => events.refetch()}
          >
            <RefreshCw size={14} className={events.isFetching ? 'spin' : ''} />
            刷新轨迹
          </button>
        )}
      </div>
      {events.isPending ? (
        <Busy />
      ) : events.error ? (
        <Problem error={events.error} retry={() => events.refetch()} />
      ) : !events.data.length ? (
        <p className="empty">尚无事件</p>
      ) : (
        <ol className="panel timeline">
          {events.data.map((event) => (
            <li key={event.seq}>
              <div>
                <span className="event-kind">{event.kind}</span>
                <time>{stamp(event.at, true)}</time>
                {event.kind === 'verification' && hasPriorChecks(task) && (
                  <small className="prior-check-label">修正前检查</small>
                )}
              </div>
              <p>{event.message}</p>
              {event.paths.map((path, index) => (
                <button
                  key={index}
                  className="link path-link"
                  onClick={() => openSource({ path, start: 0, end: 0 })}
                >
                  {path}
                  <ArrowUpRight size={14} />
                </button>
              ))}
            </li>
          ))}
        </ol>
      )}
    </>
  )
}

function Context({ refs, openSource }: { refs: Ref[]; openSource: SourceLink }) {
  if (!refs.length) return <p className="empty">当前任务还没有引用代码。</p>
  return refs.map((ref, index) => (
    <section key={index} className="panel snippet">
      <header>
        <button className="link path-link" onClick={() => openSource(ref)}>
          <FileCode2 size={15} />
          {ref.path}
          {refLabel(ref.start, ref.end)}
          <ArrowUpRight size={15} />
        </button>
        {ref.symbol && <code>{ref.symbol}</code>}
      </header>
      <pre>{ref.snippet}</pre>
    </section>
  ))
}

function Plan({ task }: { task: Task }) {
  return (
    <section className="panel plan">
      <h3>
        <MessageSquareText size={17} />
        任务描述
      </h3>
      <p>{task.prompt}</p>
      <h3>
        <Lightbulb size={17} />
        执行计划
      </h3>
      {task.plan.length ? (
        <ol>
          {task.plan.map((step, index) => (
            <li key={index}>
              <span>{index + 1}</span>
              {step}
            </li>
          ))}
        </ol>
      ) : (
        <p>尚未生成计划</p>
      )}
    </section>
  )
}

type TaskProps = {
  task: Task
  repo: Repo
  tab: string
  threadId?: string
  openSource: SourceLink
  switchTab: (tab: Tab) => void
  snapshots: SnapshotNav
  repos: Repo[]
  review: () => void
  inspectContext: () => void
  session: Session
  openTask: (id: string) => void
  act: (action: TaskAction) => void
}
export function TaskView({
  task,
  repo,
  tab,
  threadId,
  openSource,
  switchTab,
  review,
  inspectContext,
  snapshots,
  repos,
  session,
  openTask,
  act,
}: TaskProps) {
  const [trial, setTrial] = useState(false)
  const [policy, setPolicy] = useState(false)
  const patches = useMemo(() => parseDiff(task.diff), [task.diff])
  const added = patches.reduce((total, f) => total + f.added, 0)
  const deleted = patches.reduce((total, f) => total + f.deleted, 0)
  const active =
    threadId && task.diff
      ? 'diff'
      : (tabs.find(([key]) => key === tab)?.[0] ??
        (isWorking(task) || task.status === 'cancelled' || (task.status === 'failed' && !task.diff)
          ? 'events'
          : 'diff'))
  const discussion = useDiscussion(task, session, active === 'diff', threadId)
  const evidence =
    task.mode === 'external' ? (
      <ProofButton task={task} repo={repo} patch={discussion.patch} />
    ) : (
      task.diff && (
        <EvidenceButton task={task} repo={repo} patch={discussion.patch} openSource={openSource} />
      )
    )
  const proposal = task.diff && ['pending_review', 'approved', 'rejected'].includes(task.status) && (
    <ProposalDependencies
      key={JSON.stringify([
        task.id,
        task.status,
        task.repo_id,
        repo.id,
        repo.revision,
        task.review?.base_revision,
        task.review?.patch_sha256,
        task.diff,
      ])}
      task={task}
      repo={repo}
      patches={patches}
      patch={discussion.patch}
      openSource={(path, start = 0, end = 0) => openSource({ path, start, end })}
    />
  )
  const selfReview = session.role === 'reviewer' && session.actor === task.requested_by
  const title = titleOf(task)
  const rest = task.prompt
    .trim()
    .slice(title.length)
    .replace(/^[，。；\s]+/, '')
  return (
    <>
      <header className="task-heading">
        <div className="title-line">
          <h1>{title}</h1>
          <Status status={task.status} />
        </div>
        {task.status === 'pending_review' ? (
          <button
            className="btn primary action"
            disabled={selfReview}
            title={selfReview ? '请由其他评审人处理自己发起的任务' : undefined}
            onClick={review}
          >
            <MessageSquareText size={16} />
            评审变更
          </button>
        ) : task.status === 'approved' ? (
          <div className="action">
            <DownloadButton kind="patch" id={task.id} />
          </div>
        ) : (
          <TaskActions task={task} session={session} act={act} openTask={openTask} />
        )}
        {rest && <p className="task-rest">{rest}</p>}
        <div className="meta">
          <span title="任务发起人">
            <UserRound size={14} />
            {task.requested_by}
          </span>
          <span title={new Date(task.created_at).toLocaleString('zh-CN')}>
            <CalendarClock size={14} />
            {stamp(task.created_at)}
          </span>
          <span title={'基准快照 ' + repo.revision}>
            <GitCommitHorizontal size={16} />
            <code>{repo.revision.slice(0, 8)}</code>
          </span>
          {task.mode === 'external' ? (
            <span title="仅在 RepoMind 中检查外部差异">
              <GitPullRequest size={14} />
              外部补丁
            </span>
          ) : task.mode === 'demo' ? (
            <span title="固定示例，不调用远程模型">
              <FlaskConical size={14} />
              示例回放
            </span>
          ) : (
            <span>
              <Cloud size={14} />
              {task.model || '远程 Agent'}
            </span>
          )}
          {task.mode === 'remote' && task.context_digest && (
            <button className="link lineage" onClick={inspectContext}>
              <ShieldEllipsis size={14} />
              查看外发范围
            </button>
          )}
          {task.revision_of && (
            <button
              className="link lineage"
              title={'#' + task.revision_of}
              onClick={() => openTask(task.revision_of!)}
            >
              <CornerUpLeft size={14} />
              查看被驳回任务
            </button>
          )}
          {task.revision_of && task.diff && (
            <RevisionComparison task={task} repo={repo} patch={discussion.patch} />
          )}
          {task.retry_of && (
            <button
              className="link lineage"
              title={'#' + task.retry_of}
              onClick={() => openTask(task.retry_of!)}
            >
              <CornerUpLeft size={14} />
              查看原任务
            </button>
          )}
        </div>
      </header>
      <TaskDiagnosis
        task={task}
        showTokens={active !== 'events'}
        rescope={
          task.repo_id === repo.id && canRescope(task, session) ? () => act('rescope') : undefined
        }
      />
      <div className="workbench">
        <article className="main-panel">
          <nav className="tabs" aria-label="任务内容">
            {tabs.map(([key, label, Icon]) => (
              <button
                key={key}
                aria-current={active === key ? 'page' : undefined}
                onClick={() => switchTab(key)}
                disabled={key === 'impact' && !task.diff}
                title={key === 'impact' && !task.diff ? '生成代码变更后可分析影响范围' : undefined}
              >
                <Icon size={16} />
                {label}
                {key === 'diff' && !!patches.length && <span>{patches.length}</span>}
              </button>
            ))}
          </nav>
          <div className="tab-body">
            {active === 'plan' ? (
              <Plan task={task} />
            ) : active === 'events' ? (
              <Events key={task.status} task={task} repo={repo} openSource={openSource} />
            ) : active === 'refs' ? (
              task.mode === 'external' ? (
                <p className="empty">仅接收补丁，不采集外部工具的代码上下文。</p>
              ) : (
                <Context refs={task.refs} openSource={openSource} />
              )
            ) : active === 'impact' ? (
              task.diff ? (
                <ImpactView
                  repo={repo}
                  target={{ kind: 'task', id: task.id }}
                  openPath={(path) => openSource({ path, start: 0, end: 0 })}
                />
              ) : (
                <p className="empty">生成代码变更后可分析影响范围。</p>
              )
            ) : patches.length ? (
              <>
                <div className="diff-stats">
                  <Files size={15} />
                  <span>{patches.length} 个文件变更</span>
                  {evidence}
                  {proposal}
                  {proposal && (
                    <button
                      type="button"
                      className="ev-open"
                      aria-haspopup="dialog"
                      onClick={() => setPolicy(true)}
                    >
                      <ShieldCheck size={14} />
                      按当前策略复查
                    </button>
                  )}
                  {discussion.tools}
                  <Counts added={added} deleted={deleted} />
                  {added + deleted > 0 && (
                    <span aria-hidden="true" className="change-bar">
                      {added > 0 && <i style={{ flexGrow: added }} />}
                      {deleted > 0 && <i className="deletions" style={{ flexGrow: deleted }} />}
                    </span>
                  )}
                </div>

                {discussion.summary}
                {patches.map((patch, i) => (
                  <DiffFile
                    key={i}
                    file={patch}
                    annotate={discussion.annotate}
                    openSource={
                      repo.files.some((f) => f.path === patch.path)
                        ? () => {
                            const start = patch.rows.find((row) => row.before)?.before ?? 0
                            openSource({ path: patch.path, start, end: start })
                          }
                        : undefined
                    }
                  />
                ))}
              </>
            ) : task.diff ? (
              <>
                <div className="diff-stats">
                  {evidence}
                  {proposal}
                </div>
                <pre className="panel fallback">{task.diff}</pre>
              </>
            ) : isWorking(task) ? (
              <Busy label="正在准备变更" />
            ) : (
              <p className="empty">此任务没有生成代码变更。</p>
            )}
          </div>
        </article>
        <aside className="side-panel">
          <Summary task={task} />
          {(task.review || task.status === 'approved') && (
            <section className="panel reviewed">
              <header>
                <h3>
                  <MessageSquareText size={16} />
                  评审意见
                </h3>
                <Status status={task.status} />
              </header>
              {task.review && (
                <>
                  <p>{task.review.comment}</p>
                  <small className="muted">
                    {task.review.actor} · {stamp(task.review.at)}
                  </small>
                </>
              )}
              {task.status === 'approved' && (
                <div className="handoff">
                  <DownloadButton kind="handoff" id={task.id} />
                  <small>含 PR 草稿、补丁、基线源码及验证记录</small>
                  <VerifyHandoff task={task} repo={repo} />
                  <button type="button" className="btn trial-trigger" onClick={() => setTrial(true)}>
                    <GitCompareArrows size={15} />
                    跨快照试应用
                  </button>
                </div>
              )}
            </section>
          )}
          {task.status === 'approved' && (
            <SnapshotCard task={task} repo={repo} session={session} nav={snapshots} />
          )}
          <Checks task={task} />
          <References refs={task.refs} openSource={openSource} showAll={() => switchTab('refs')} />
        </aside>
      </div>
      {policy && proposal && (
        <Dialog title="按当前策略复查" close={() => setPolicy(false)} large>
          <Feature>
            <PolicyReview task={task} repo={repo} patch={discussion.patch} />
          </Feature>
        </Dialog>
      )}
      {trial && task.status === 'approved' && (
        <TransplantDialog task={task} repo={repo} repos={repos} close={() => setTrial(false)} />
      )}
    </>
  )
}
