import { useMutation, type QueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Activity, AlertTriangle, ArrowUpRight, CircleMinus, RotateCcw, Square } from 'lucide-react'
import { ApiError, useApi, type Task, type Session } from './api'
import { Dialog, Problem, isWorking } from './ui'
import { QuotaPanel, useRefreshQuota } from './Quota'

export type TaskAction = 'cancel' | 'retry' | 'revise' | 'rescope'

export function canRevise(task: Task, session: Session) {
  return (
    !session.demo &&
    session.remote_enabled &&
    isOwner(task, session) &&
    task.mode === 'remote' &&
    task.status === 'rejected' &&
    task.review?.decision === 'reject' &&
    !!task.rejection_digest &&
    !!task.context_digest &&
    !task.revision_id
  )
}

function canRetry(task: Task) {
  return (task.status === 'failed' || task.status === 'cancelled') && !task.retry_id
}
function isOwner(task: Task, session: Session) {
  return session.role === 'developer' && session.actor === task.requested_by
}

type TaskActionsProps = {
  session: Session
  task: Task
  openTask: (id: string) => void
  act: (action: TaskAction) => void
}

export function TaskActions({ task, session, openTask, act }: TaskActionsProps) {
  if (task.mode === 'external') return null
  const revision = task.revision_id
  if (revision)
    return (
      <button className="btn action" onClick={() => openTask(revision)}>
        查看返修任务
        <ArrowUpRight size={15} />
      </button>
    )
  if (canRevise(task, session))
    return (
      <button className="btn action primary" onClick={() => act('revise')}>
        <RotateCcw size={15} />
        发起返修
      </button>
    )
  const next = task.retry_id
  if (next)
    return (
      <button className="btn action" onClick={() => openTask(next)}>
        查看重试任务
        <ArrowUpRight size={15} />
      </button>
    )
  if (!isOwner(task, session)) return null
  if (isWorking(task))
    return (
      <button className="btn action cancel-task" onClick={() => act('cancel')}>
        <Square size={14} />
        取消任务
      </button>
    )
  if (canRetry(task))
    return (
      <button
        className={canRescope(task, session) ? 'btn action' : 'btn action primary'}
        onClick={() => act('retry')}
      >
        <RotateCcw size={15} />
        重试任务
      </button>
    )
  return null
}

const stopCodes = new Set([
  'provider_truncated',
  'provider_refused',
  'provider_tool',
  'provider_protocol',
])
export function providerStop(task: Task) {
  return task.status === 'failed' &&
    task.mode === 'remote' &&
    task.diagnosis &&
    stopCodes.has(task.diagnosis.code)
    ? task.diagnosis
    : null
}

// Require an explicit preflight record. Earlier calls only corroborate its
// stage; a missing stage is never guessed from the usage counter.
export function budgetStop(task: Task) {
  const d = task.diagnosis
  if (
    task.status !== 'failed' ||
    task.mode !== 'remote' ||
    task.diff ||
    d?.code !== 'context_budget' ||
    !d.budget
  )
    return null
  const { stage, budget: b } = d
  if (stage !== 'edit' && stage !== 'repair') return null
  const repair = stage === 'repair'
  if (
    typeof d.title !== 'string' ||
    !d.title.trim() ||
    typeof d.action !== 'string' ||
    !d.action.trim() ||
    ![b.characters, b.limit, b.over_by, b.source_json, b.repair_extra].every(Number.isSafeInteger) ||
    b.limit !== 48000 ||
    b.characters <= b.limit ||
    b.characters > 1_048_576 ||
    b.over_by !== b.characters - b.limit ||
    b.source_json < 2 ||
    b.source_json >= b.characters - b.repair_extra ||
    (repair ? b.repair_extra <= 0 || b.characters - b.repair_extra > b.limit : b.repair_extra !== 0) ||
    task.usage?.calls !== (repair ? 2 : 1)
  )
    return null
  return { stage, budget: b, title: d.title, action: d.action, code: d.code }
}

const fmt = (value: number) => value.toLocaleString('zh-CN')

export function canRescope(task: Task, session: Session) {
  return (
    !session.demo &&
    session.remote_enabled &&
    isOwner(task, session) &&
    !task.retry_id &&
    !task.revision_id &&
    !!task.context_digest &&
    /^[a-f0-9]{64}$/.test(task.context_digest) &&
    !!budgetStop(task)
  )
}

function BudgetDiagnosis({
  record,
  rescope,
}: {
  record: NonNullable<ReturnType<typeof budgetStop>>
  rescope?: () => void
}) {
  const { stage, budget: b, title, code, action } = record
  return (
    <section className="diagnosis failure provider-stop" aria-label="任务诊断">
      <div role="group" aria-label="发送前拦截">
        <div className="provider-result">
          <h3>
            <AlertTriangle size={16} />
            {title}
            <code>{code}</code>
          </h3>
          <div className="provider-flags">
            <strong>{stage === 'repair' ? '修正' : '编辑'}阶段 · 发送前拦截</strong>
          </div>
        </div>
        <div className="preflight-totals">
          <span>
            业务 JSON {fmt(b.characters)} / {fmt(b.limit)} 字符
          </span>
          <strong>超出 {fmt(b.over_by)} 字符</strong>
          <div>
            其中：<span>源码 JSON {fmt(b.source_json)} 字符</span>
            {stage === 'repair' && <span>修正附加 {fmt(b.repair_extra)} 字符</span>}
          </div>
        </div>
      </div>
      <p>本步未发出请求，未登记额度。此前步骤可能已有用量，字符数不能直接换算为 Token。</p>
      <p className="diagnosis-detail">{action}</p>
      {rescope && (
        <button type="button" className="btn primary rescope" onClick={rescope}>
          <ArrowUpRight size={15} />
          调整范围新建
        </button>
      )}
    </section>
  )
}

function ProviderDiagnosis({
  task,
  diagnosis,
  showTokens,
}: {
  task: Task
  diagnosis: NonNullable<Task['diagnosis']>
  showTokens: boolean
}) {
  const { stage, code, title, action } = diagnosis
  const { calls, reported_calls: reported, input_tokens: input, output_tokens: output } = task.usage
  // Never infer a stage from a call count or parse a provider's free-form response.
  const label =
    stage === 'planning' ? '规划' : stage === 'edit' ? '编辑' : stage === 'repair' ? '修正' : null
  const known = reported != null && Number.isSafeInteger(reported) && reported >= 0 && reported <= calls
  return (
    <section className="diagnosis failure provider-stop" aria-label="任务诊断">
      <div className="provider-result">
        <h3>
          <AlertTriangle size={16} />
          {title}
          <code>{code}</code>
        </h3>
        <div className="provider-flags">
          <strong>{label ? label + '阶段终止' : '终止阶段未记录'}</strong>
          {!task.diff && <span>未生成可评审补丁</span>}
        </div>
      </div>
      <p>{action}</p>
      <div className="provider-facts" role="group" aria-label="调用记录">
        <span>
          <Activity size={14} />
          已登记 {calls} 次请求{known && calls > 0 ? '，完整回报 ' + reported + '/' + calls : ''}
        </span>
        {showTokens && (
          <span>
            {known && reported > 0
              ? '已回报用量 · 输入 ' + input + ' / 输出 ' + output + ' tokens'
              : '用量未知'}
          </span>
        )}
        <small>登记不代表请求已送达，也不代表实际费用。</small>
      </div>
    </section>
  )
}

export function TaskDiagnosis({
  task,
  showTokens = true,
  rescope,
}: {
  task: Task
  showTokens?: boolean
  rescope?: () => void
}) {
  const denied = budgetStop(task)
  if (denied) return <BudgetDiagnosis record={denied} rescope={rescope} />
  const stopped = providerStop(task)
  if (stopped) return <ProviderDiagnosis task={task} diagnosis={stopped} showTokens={showTokens} />
  const cancelled = task.status === 'cancelled'
  if (!cancelled && task.status !== 'failed')
    return task.error ? <Problem error={new Error(task.error)} /> : null
  const diagnosis = task.diagnosis
  const Icon = cancelled ? CircleMinus : AlertTriangle
  return (
    <section className={'diagnosis ' + (cancelled ? 'stopped' : 'failure')} aria-label="任务诊断">
      <Icon size={17} />
      <div>
        <h3>
          {(typeof diagnosis?.title === 'string' && diagnosis.title) ||
            (cancelled ? '任务已取消' : '任务执行失败')}
          {diagnosis?.code && <code>{diagnosis.code}</code>}
        </h3>
        <p>
          {(typeof diagnosis?.action === 'string' && diagnosis.action) ||
            '可在运行轨迹中查看最后完成的步骤。'}
        </p>
        {task.error && task.error !== diagnosis?.title && task.error !== diagnosis?.action && (
          <p className="diagnosis-detail">{task.error}</p>
        )}
      </div>
    </section>
  )
}

export function recordTask(client: QueryClient, next: Task, parent?: Task) {
  const key = (t: Task) => ['task', t.repo_id, t.id]
  // Fence in-flight GETs before writing a newer mutation result. A stale running
  // response must never restart a cancelled task's stream or polling interval.
  void client.cancelQueries({ queryKey: ['tasks'], exact: true })
  void client.cancelQueries({ queryKey: key(next), exact: true })
  client.setQueryData(key(next), next)
  const link =
    parent && next.revision_of === parent.id ? { revision_id: next.id } : { retry_id: next.id }
  if (parent) {
    void client.cancelQueries({ queryKey: key(parent), exact: true })
    client.setQueryData<Task>(key(parent), (old) => ({ ...(old || parent), ...link }))
    void client.invalidateQueries({ queryKey: key(parent), refetchType: 'none' })
  }
  client.setQueryData<Task[]>(['tasks'], (old = []) => {
    const existing = old
      .filter((t) => t.id !== next.id)
      .map((t) => (t.id === parent?.id ? { ...t, ...link } : t))
    return [next, ...existing].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
  })
  const id = parent?.id ?? next.id
  void client.cancelQueries({ queryKey: ['events', id] })
  void client.invalidateQueries({ queryKey: ['events', id], refetchType: 'none' })
  void client.invalidateQueries({ queryKey: ['tasks'], exact: true })
}

type Props = {
  task: Task
  session: Session
  action: Exclude<TaskAction, 'revise' | 'rescope'>
  close: () => void
  done: (next: Task) => void
  refresh: () => void
}

export function LifecycleDialog({ task, session, action, close, done, refresh }: Props) {
  const api = useApi()
  const [reason, setReason] = useState('')
  const [consent, setConsent] = useState(false)
  const cancel = action === 'cancel'
  const remote = task.mode === 'remote'
  const denied = budgetStop(task)
  const refreshQuota = useRefreshQuota(session)
  const available = isOwner(task, session) && (cancel ? isWorking(task) : canRetry(task))
  const mutation = useMutation({
    networkMode: 'always',
    retry: false,
    mutationFn: () =>
      cancel ? api.cancelTask(task.id, reason.trim()) : api.retryTask(task.id, remote && consent),
    onSuccess: (next) => done(next),
    onSettled: () => {
      if (!cancel && remote) refreshQuota()
    },
    onError: (error) => {
      if (
        error instanceof ApiError &&
        (error.status === 409 || error.status === 0 || error.status >= 500)
      )
        refresh()
    },
  })
  const pending = mutation.isPending
  const blocked = pending || !available || (!cancel && remote && (!session.remote_enabled || !consent))
  const uncertain =
    mutation.error instanceof ApiError && (mutation.error.status === 0 || mutation.error.status >= 500)
  return (
    <Dialog title={cancel ? '取消任务' : '重试任务'} close={close} busy={pending}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (!blocked) mutation.mutate()
        }}
      >
        <p className="review-prompt">{task.prompt}</p>
        {!available ? (
          <p className="warning" role="status">
            任务状态已变化。请关闭此窗口查看最新结果。
          </p>
        ) : cancel ? (
          <>
            <p className="hint">
              排队中的任务将停止调度，执行中的任务将在当前步骤结束后停止。
              {remote
                ? '已经发出的远程请求仍可能产生费用。'
                : '示例回放不调用远程模型，不产生模型费用。'}
            </p>
            <label className="field">
              取消原因（可选）
              <textarea
                aria-label="取消原因"
                rows={3}
                maxLength={240}
                placeholder="说明取消原因，请勿填写敏感信息…"
                value={reason}
                disabled={pending}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <p className="hint reason-limit">{reason.length} / 240</p>
          </>
        ) : (
          <>
            <p className="hint">
              将沿用原任务的仓库快照和任务描述，新建一条独立记录。原任务及运行轨迹会保留。
              {!denied &&
                remote &&
                task.context_digest &&
                '重试沿用原任务的外发范围；如需调整，请新建任务。'}
            </p>
            {denied && (
              <p className="warning" role="note">
                重试沿用原外发范围，仍可能超限。建议新建任务，调整外发范围后重新预览。
              </p>
            )}
            {remote && <QuotaPanel session={session} />}
            {remote ? (
              session.remote_enabled ? (
                <label className="consent">
                  <input
                    type="checkbox"
                    required
                    aria-label="确认远程重试"
                    checked={consent}
                    disabled={pending}
                    onChange={(e) => setConsent(e.target.checked)}
                  />
                  <span>
                    我同意将任务描述和检索到的相关源码再次发送至远程模型{' '}
                    <b>{task.model || session.model || 'API'}</b>，本次重试可能产生新的费用。
                  </span>
                </label>
              ) : (
                <p className="warning">当前服务未启用远程模型，暂时无法重试。</p>
              )
            ) : (
              <p className="hint">示例回放不调用远程模型，不产生模型费用。</p>
            )}
          </>
        )}
        {mutation.error && <Problem error={mutation.error} />}
        {uncertain && available && (
          <p className="hint">
            未收到明确结果，请先核对最新任务状态。{!cancel && '再次提交将沿用同一请求标识。'}
          </p>
        )}
        <footer>
          <button type="button" className="btn" disabled={pending} onClick={close}>
            {!available || mutation.error ? '返回任务' : cancel ? '继续执行' : '暂不重试'}
          </button>
          {available && (
            <button
              type="submit"
              disabled={blocked}
              className={'btn ' + (cancel ? 'danger' : 'primary')}
            >
              {pending ? '正在提交…' : cancel ? '确认取消' : '确认重试'}
            </button>
          )}
        </footer>
      </form>
    </Dialog>
  )
}
