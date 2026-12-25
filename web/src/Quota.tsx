import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Gauge, RefreshCw } from 'lucide-react'
import { useApi, type Quota, type Session, type Task } from './api'
import { isWorking } from './ui'

const key = (session: Session) => ['quota', session.workspace, session.role, session.actor]
export const hasQuota = (session: Session) => !session.demo && session.remote_enabled

function valid(value: Quota) {
  const { day, reset_at, used, limit, remaining, exhausted } = value
  const nonnegative = (n: number) => Number.isSafeInteger(n) && n >= 0
  return (
    /^\d{4}-\d{2}-\d{2}$/.test(day) &&
    Number.isFinite(Date.parse(reset_at)) &&
    nonnegative(used) &&
    exhausted === (remaining === 0) &&
    (limit === null ? remaining === null : nonnegative(limit) && remaining === Math.max(0, limit - used))
  )
}

export function useRefreshQuota(session: Session) {
  const client = useQueryClient()
  return () => {
    if (hasQuota(session)) void client.invalidateQueries({ queryKey: key(session), exact: true })
  }
}

function useQuota(session: Session, running?: boolean) {
  const api = useApi()
  const query = useQuery({
    queryKey: key(session),
    queryFn: async ({ signal }) => {
      const current = await api.quota(signal)
      if (!valid(current)) throw new Error('额度数据异常')
      return current
    },
    enabled: hasQuota(session),
    retry: false,
    gcTime: 0,
    staleTime: 15000,
    refetchOnWindowFocus: true,
    // Only the persistent header owns a timer. Align the next tick to the UTC
    // boundary, but never spin when a device clock is ahead of the service.
    refetchInterval:
      running === undefined
        ? false
        : ({ state }) => {
            const normal = running ? 10000 : 60000
            if (!state.data || state.error) return normal
            const untilReset = Date.parse(state.data.reset_at) - Date.now()
            return untilReset > 0 ? Math.min(normal, untilReset + 100) : normal
          },
  })
  const reset = query.data && Date.parse(query.data.reset_at)
  const crossed = !!reset && query.dataUpdatedAt < reset && reset <= Date.now()
  return { query, data: query.isError || crossed ? undefined : query.data }
}
type Props = { session: Session }
export function QuotaBadge({
  session,
  task,
  running,
  open,
  expanded,
}: Props & { task?: Task; running: boolean; open: () => void; expanded: boolean }) {
  const { query, data } = useQuota(session, running)
  const client = useQueryClient()
  const previous = useRef<Task | undefined>(undefined)
  useEffect(() => {
    const before = previous.current
    previous.current = task
    if (
      hasQuota(session) &&
      task?.mode === 'remote' &&
      before?.id === task.id &&
      (before.usage.calls !== task.usage.calls || isWorking(before) !== isWorking(task))
    ) {
      void client.invalidateQueries({ queryKey: key(session), exact: true })
    }
  }, [task, session, client])
  if (!hasQuota(session)) return null
  const label = !data
    ? query.isFetching
      ? '额度查询中'
      : '额度未知'
    : data.remaining === null
      ? '未设上限'
      : data.exhausted
        ? '额度已用尽'
        : '剩余 ' + data.remaining + ' 次'
  return (
    <button
      className="quota-badge"
      data-low={data?.remaining != null && data.remaining < 3}
      aria-label="今日请求额度"
      aria-expanded={expanded}
      aria-haspopup="dialog"
      onClick={open}
      title={'今日请求额度 · ' + label}
    >
      <Gauge size={15} />
      <span>今日请求</span>
      <b className="ellipsis">{label}</b>
    </button>
  )
}

export function QuotaPanel({ session }: Props) {
  const { query, data } = useQuota(session)
  if (!hasQuota(session)) return null
  const low = data?.remaining != null && data.remaining < 3
  return (
    <section className="quota-panel" data-low={low} aria-label="工作区请求额度">
      <header>
        <h3>
          <Gauge size={15} />
          工作区请求额度
        </h3>
        <button
          type="button"
          aria-label="刷新请求额度"
          title="刷新请求额度"
          disabled={query.isFetching}
          className="icon-btn"
          onClick={() => query.refetch()}
        >
          <RefreshCw size={14} className={query.isFetching ? 'spin' : ''} />
        </button>
      </header>
      {!data ? (
        <p aria-live="polite">
          {query.isFetching ? '正在查询额度…' : '暂无可用额度数据，请刷新。实际额度以服务端为准。'}
        </p>
      ) : (
        <>
          <div className="quota-summary" aria-live="polite">
            <strong>
              {data.limit === null
                ? '已登记 ' + data.used + ' 次'
                : '已登记 ' + data.used + ' / ' + data.limit + ' 次'}
            </strong>
            <b>{data.remaining === null ? '未设上限' : '剩余 ' + data.remaining + ' 次'}</b>
          </div>
          {data.limit !== null && data.limit > 0 && (
            <progress
              max={data.limit}
              value={Math.min(data.used, data.limit)}
              aria-label="已用请求额度"
            />
          )}
          <p className="quota-meta">
            {data.day} · 每日 <time dateTime={data.reset_at}>UTC 00:00</time> 重置
          </p>
          {data.exhausted ? (
            <p className="quota-warning">
              <strong>今日额度已用尽</strong>
              。新提交和重试将被拒绝。预览、取消和历史不受影响；如上次提交结果未知，可用原标识核对。
            </p>
          ) : (
            low && (
              <p className="quota-warning">
                {data.remaining === 1
                  ? '剩余次数不足常规规划与编辑两次请求。'
                  : '如需修正，剩余次数可能不足。'}
              </p>
            )
          )}
        </>
      )}
      <p>
        按工作区共享，远程请求在发出前登记，次数不代表费用。规划和编辑通常各 1 次，修正最多再用 1
        次。额度不预留，并发时任务可能中途停止。
      </p>
    </section>
  )
}
