import './insights.css'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import {
  Activity,
  ArrowUpRight,
  ChartNoAxesColumn,
  CircleAlert,
  Clock3,
  Cloud,
  Download,
  FlaskConical,
  GitPullRequest,
  Layers,
  RefreshCw,
  Timer,
  Workflow,
  Wrench,
} from 'lucide-react'
import { useApi, type Insights, type InsightsFilter, type Repo, type Stage, type Task } from './api'
import { Busy, Problem, statusLabels } from './ui'

const fmt = (n: number) => n.toLocaleString('en-US')
function utc(value: string) {
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 16).replace('T', ' ') : '—'
}
type Navigation = (repoId: string, taskId: string) => void
type Preferences = { days: string; mode: Task['mode']; scope: Insights['scope'] }
type Props = {
  repo?: Repo
  repos: Repo[]
  params: URLSearchParams
  demo: boolean
  change: (next: Preferences) => void
  openTask: Navigation
}

function ExportButton({ filter, disabled }: { filter: InsightsFilter; disabled: boolean }) {
  const api = useApi()
  const report = useMutation({ mutationFn: () => api.exportInsights(filter) })
  return (
    <div className="download">
      <button
        className="btn primary"
        aria-label="导出观测报告"
        title="下载当前筛选范围的脱敏 HTML 报告"
        disabled={disabled || report.isPending}
        onClick={() => report.mutate()}
      >
        <Download size={15} />
        {report.isPending ? '正在导出…' : '导出观测报告'}
      </button>
      {report.error && <Problem error={report.error} />}
    </div>
  )
}

export function InsightsView({ repos, repo, params, demo, change, openTask }: Props) {
  const api = useApi()
  const days = ([1, 7, 30] as const).find((day) => String(day) === params.get('days')) ?? 7
  const mode =
    (['remote', 'demo'] as const).find((m) => m === params.get('mode')) ?? (demo ? 'demo' : 'remote')
  const scoped = params.get('scope') === 'repository'
  const scope = scoped ? 'repository' : 'workspace'
  const valid = !scoped || (!!repo && (!params.get('repo') || params.get('repo') === repo.id))
  const filter: InsightsFilter = { mode, days, ...(scoped && repo && { repo_id: repo.id }) }
  const query = useQuery({
    queryKey: ['insights', filter],
    queryFn: ({ signal }) => api.insights(filter, signal),
    // Reopen against current data after a review, cancellation or retry.
    enabled: valid,
    staleTime: 0,
    refetchInterval: 60000,
  })
  const update = (values: Partial<Preferences>) => change({ days: String(days), mode, scope, ...values })
  const value = query.data
  const key = [mode, days, filter.repo_id].join(':')
  return (
    <section className="ops" aria-label="运行观测仪表盘">
      <header className="sub-heading">
        <h1>运行观测</h1>
        <div className="toolbar">
          <button
            className="icon-btn"
            disabled={query.isFetching || !valid}
            onClick={() => query.refetch()}
            title="刷新观测"
            aria-label="刷新观测"
          >
            <RefreshCw size={16} className={query.isFetching ? 'spin' : ''} />
          </button>
          <ExportButton key={key} filter={filter} disabled={!valid || !value} />
        </div>
      </header>
      <div className="ops-filters">
        <div role="group" aria-label="任务类型">
          <button aria-pressed={mode === 'demo'} onClick={() => update({ mode: 'demo' })}>
            <FlaskConical size={14} />
            示例回放
          </button>
          <button aria-pressed={mode === 'remote'} onClick={() => update({ mode: 'remote' })}>
            <Cloud size={14} />
            远程任务
          </button>
        </div>
        <div role="group" aria-label="统计范围">
          <button aria-pressed={!scoped} onClick={() => update({ scope: 'workspace' })}>
            当前工作区
          </button>
          <button
            aria-pressed={scoped}
            disabled={!repo}
            title={repo?.name || '尚无仓库'}
            onClick={() => update({ scope: 'repository' })}
          >
            仅当前仓库
          </button>
        </div>
        <div role="group" aria-label="观测窗口">
          {([1, 7, 30] as const).map((day) => (
            <button key={day} aria-pressed={days === day} onClick={() => update({ days: String(day) })}>
              {day === 1 ? '24 小时' : day + ' 天'}
            </button>
          ))}
        </div>
      </div>
      {!valid ? (
        <p className="warning" role="alert">
          此仓库不可用。请选择其他仓库，或切换到当前工作区。
        </p>
      ) : query.isPending ? (
        <Busy label="正在汇总任务" />
      ) : query.isError ? (
        <Problem error={query.error} retry={() => query.refetch()} />
      ) : (
        value && (
          <>
            <div className="ops-window">
              <span>
                <Clock3 size={14} />
                {utc(value.window_start)} 至 {utc(value.window_end)} UTC
              </span>
              {scoped && repo && (
                <span className="ops-repo" title={repo.name}>
                  {repo.name}
                </span>
              )}
              <span>{mode === 'demo' ? '仅示例回放 · 不调用模型' : '仅远程任务'} · 按创建时间统计</span>
            </div>
            {value.truncated && (
              <p className="warning" role="status">
                部分样本 · 本窗口内仅统计最新 {fmt(value.limit)} 条任务，较早的记录未计入。
              </p>
            )}
            {value.total === 0 ? (
              <div className="panel ops-empty">
                <ChartNoAxesColumn size={30} />
                <h2>暂无样本</h2>
                <p>所选时间内没有符合条件的任务。可切换任务类型、窗口或统计范围。</p>
              </div>
            ) : (
              <>
                <Totals data={value} />
                <div className="ops-grid">
                  <Trend key={key} data={value} />
                  <Distribution data={value} />
                  <Timings data={value} />
                  <Usage data={value} />
                  <Failures data={value} repos={repos} openTask={openTask} />
                  <Diagnoses data={value} />
                </div>
              </>
            )}
          </>
        )
      )}
    </section>
  )
}

function Totals({ data }: { data: Insights }) {
  const s = data.statuses
  const ready = s.pending_review + s.approved + s.rejected
  return (
    <dl className="ops-totals" aria-label="任务概览">
      <div className="panel">
        <dt>
          任务总数
          <Layers size={17} />
        </dt>
        <dd>{fmt(data.total)}</dd>
        <dd>含 {fmt(data.retries)} 个重试任务</dd>
      </div>
      <div className="panel">
        <dt>
          进入评审
          <GitPullRequest size={17} />
        </dt>
        <dd>{fmt(ready)}</dd>
        <dd>
          已通过 {fmt(s.approved)} · 已驳回 {fmt(s.rejected)}
        </dd>
      </div>
      <div className="panel">
        <dt>
          执行失败
          <CircleAlert size={17} />
        </dt>
        <dd>{fmt(s.failed)}</dd>
        <dd>另有 {fmt(s.cancelled)} 个已取消</dd>
      </div>
      <div className="panel">
        <dt>
          触发自动修复
          <Wrench size={17} />
        </dt>
        <dd>{fmt(data.repairs)}</dd>
        <dd>其中 {fmt(data.recovered)} 个进入评审</dd>
      </div>
    </dl>
  )
}

function Trend({ data }: { data: Insights }) {
  const { trend } = data
  // Bucket timestamps move with the rolling window. Retain keyboard selection by position on refresh.
  const [picked, setPicked] = useState<number>()
  const selected =
    (picked === undefined ? undefined : trend[picked]) ??
    [...trend].reverse().find((row) => row.total > 0) ??
    trend.at(-1)
  const high = Math.max(1, ...trend.map((row) => row.total))
  const top = high === 1 ? high : Math.ceil(high / 2) * 2
  const n = trend.length
  const ticks = Math.min(n, data.days === 7 ? 7 : 5)
  const label = (start: string) =>
    data.days === 1 ? utc(start).slice(11) : utc(start).slice(5, 10).replace('-', '/')
  return (
    <section className="panel ops-trend" aria-label="任务趋势">
      <header>
        <h3>
          <Activity size={16} />
          任务趋势
        </h3>
        <div className="ops-legend">
          <span>进入评审</span>
          <span>失败</span>
          <span>其他状态</span>
        </div>
      </header>
      {!selected ? (
        <p className="empty">暂无趋势记录</p>
      ) : (
        <>
          <div className="ops-plot">
            <div className="ops-lines" aria-hidden="true">
              <span data-count={fmt(top)} />
              {top > 1 && <span data-count={fmt(top / 2)} />}
              <span data-count="0" />
            </div>
            <div
              className="ops-bars"
              role="group"
              aria-label={data.days === 1 ? '每小时任务量' : '每日任务量'}
              aria-description="用左右方向键切换时间，Home 和 End 跳至首尾"
            >
              {trend.map((row, index) => {
                const other = row.total - row.failed - row.ready
                const summary =
                  utc(row.start) +
                  ' UTC 起，任务 ' +
                  row.total +
                  '，进入评审 ' +
                  row.ready +
                  '，失败 ' +
                  row.failed
                return (
                  <button
                    key={index}
                    tabIndex={row === selected ? 0 : -1}
                    aria-pressed={row === selected}
                    aria-label={summary}
                    title={summary}
                    onFocus={() => setPicked(index)}
                    onClick={() => setPicked(index)}
                    onKeyDown={(event) => {
                      const next = new Map([
                        ['ArrowLeft', index - 1],
                        ['ArrowRight', index + 1],
                        ['Home', 0],
                        ['End', n - 1],
                      ]).get(event.key)
                      if (next === undefined) return
                      event.preventDefault()
                      event.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus()
                    }}
                  >
                    <span style={{ height: (100 * row.total) / top + '%' }}>
                      {other > 0 && <i style={{ flexGrow: other }} />}
                      {row.failed > 0 && (
                        <i className="failed-segment" style={{ flexGrow: row.failed }} />
                      )}
                      {row.ready > 0 && <i className="ready-segment" style={{ flexGrow: row.ready }} />}
                    </span>
                  </button>
                )
              })}
            </div>
            <div className="ops-axis" aria-hidden="true">
              {Array.from({ length: ticks }, (_, i) => {
                const index = ticks === 1 ? 0 : Math.round((i * (n - 1)) / (ticks - 1))
                return (
                  <span key={index} style={{ left: ((index + 0.5) / n) * 100 + '%' }}>
                    {label(trend[index].start)}
                  </span>
                )
              })}
            </div>
          </div>
          <div className="ops-reading" aria-live="polite">
            <time dateTime={selected.start}>{utc(selected.start).slice(5)} UTC 起</time>
            <span>
              总数 <b>{fmt(selected.total)}</b>
            </span>
            <span>
              进入评审 <b>{fmt(selected.ready)}</b>
            </span>
            <span>
              失败 <b>{fmt(selected.failed)}</b>
            </span>
          </div>
        </>
      )}
    </section>
  )
}

const statusColors: Record<Task['status'], string> = {
  approved: '#26a67e',
  pending_review: '#e6a44b',
  running: '#585dec',
  queued: '#b5bdeb',
  failed: '#e75e76',
  rejected: '#9a73dd',
  cancelled: '#c5cada',
}
const outcomes = Object.keys(statusColors) as Task['status'][]
function Distribution({ data }: { data: Insights }) {
  const { statuses, total } = data
  let offset = 0
  const parts = outcomes.map((status) => {
    const length = (100 * statuses[status]) / total
    const part = { status, start: offset, length }
    offset += length
    return part
  })
  return (
    <section className="panel ops-distribution" aria-label="状态分布">
      <header>
        <h3>状态分布</h3>
        <small>按当前状态</small>
      </header>
      <div className="ops-status">
        <div className="ops-ring" aria-hidden="true">
          <svg viewBox="0 0 120 120" fill="none">
            {parts
              .filter((item) => item.length > 0)
              .map(({ status, start, length }) => (
                <circle
                  key={status}
                  cx="60"
                  cy="60"
                  r="51"
                  pathLength="100"
                  stroke={statusColors[status]}
                  strokeWidth={13}
                  strokeDasharray={length + ' ' + (100 - length)}
                  strokeDashoffset={-start}
                  transform="rotate(-90 60 60)"
                />
              ))}
          </svg>
          <span>
            {fmt(total)}
            <small>任务</small>
          </span>
        </div>
        <dl>
          {outcomes.map((status) => (
            <div key={status}>
              <dt>
                <i style={{ background: statusColors[status] }} />
                {statusLabels[status]}
              </dt>
              <dd>{fmt(statuses[status])}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  )
}

const stageLabels: Record<Stage, string> = {
  queue: '排队',
  execution: '执行',
  model: '模型请求',
  verification: '验证',
  review: '评审',
}
function duration(ms: number | null) {
  if (ms === null) return '—'
  if (ms === 0) return '0 ms'
  if (ms < 1) return '<1 ms'
  const unit = ms >= 3600000 ? 'h' : ms >= 60000 ? 'min' : ms >= 1000 ? 's' : 'ms'
  const amount = ms / { h: 3600000, min: 60000, s: 1000, ms: 1 }[unit]
  return amount.toLocaleString('en-US', { maximumFractionDigits: unit === 'ms' ? 0 : 2 }) + ' ' + unit
}
function Timings({ data }: { data: Insights }) {
  return (
    <section className="panel ops-times" aria-label="阶段耗时">
      <header>
        <h3>
          <Timer size={16} />
          阶段耗时
        </h3>
        <small>仅统计有效样本</small>
      </header>
      <table aria-label="阶段耗时分位数">
        <thead>
          <tr>
            <th scope="col">阶段</th>
            <th scope="col">样本</th>
            <th scope="col">P50</th>
            <th scope="col">P95</th>
          </tr>
        </thead>
        <tbody>
          {(Object.keys(stageLabels) as Stage[]).map((stage) => {
            const row = data.latency[stage]
            return (
              <tr key={stage}>
                <th scope="row">{stageLabels[stage]}</th>
                <td>{fmt(row.count)}</td>
                <td>{duration(row.p50_ms)}</td>
                <td>{duration(row.p95_ms)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </section>
  )
}

function Usage({ data }: { data: Insights }) {
  const { calls, reported_calls: reported, input_tokens, output_tokens } = data.usage
  return (
    <section className="panel ops-usage" aria-label="调用与用量">
      <header>
        <h3>
          <Workflow size={16} />
          调用与用量
        </h3>
        <small>{data.mode === 'demo' ? '示例回放' : '远程任务'}</small>
      </header>
      <div className="ops-coverage">
        <span>完整回报 / 登记调用</span>
        <b>
          {fmt(reported)} / {fmt(calls)}
        </b>
      </div>
      {calls > 0 ? (
        <progress aria-label="用量回报覆盖" value={reported} max={calls} />
      ) : (
        <div className="ops-no-usage" />
      )}
      <dl>
        <div>
          <dt>输入 Token</dt>
          <dd>{reported ? fmt(input_tokens) : '—'}</dd>
        </div>
        <div>
          <dt>输出 Token</dt>
          <dd>{reported ? fmt(output_tokens) : '—'}</dd>
        </div>
      </dl>
      <p>
        {data.mode === 'demo'
          ? '示例回放不调用远程模型，不计入远程用量。'
          : '仅汇总完整回报的调用。未回报用量或 Token 为 0 不代表免费。'}
      </p>
    </section>
  )
}

function Failures({ data, repos, openTask }: { data: Insights; repos: Repo[]; openTask: Navigation }) {
  const names = new Map(repos.map((r) => [r.id, r.name]))
  return (
    <section className="panel ops-failures" aria-label="近期失败任务">
      <header>
        <h3>近期失败任务</h3>
        <small>最多 12 条 · UTC</small>
      </header>
      {data.failures.length ? (
        <div>
          {data.failures.slice(0, 12).map((row, index) => (
            <button
              key={row.task_id}
              onClick={() => openTask(row.repo_id, row.task_id)}
              aria-label={'查看失败任务 #' + row.task_id.slice(0, 8)}
              aria-describedby={'failure-detail-' + index + ' failure-repo-' + index}
            >
              <CircleAlert size={16} />
              <span id={'failure-detail-' + index}>
                <strong>{row.title}</strong>
                <code>{row.code}</code>
              </span>
              <span>
                <code>#{row.task_id.slice(0, 8)}</code>
                <small id={'failure-repo-' + index} className="ellipsis">
                  {names.get(row.repo_id) || row.repo_id}
                </small>
              </span>
              <time dateTime={row.created_at}>{utc(row.created_at).slice(5)}</time>
              <ArrowUpRight size={15} />
            </button>
          ))}
        </div>
      ) : (
        <p className="empty">当前窗口没有失败记录。</p>
      )}
    </section>
  )
}

function Diagnoses({ data }: { data: Insights }) {
  return (
    <section className="panel ops-diagnoses" aria-label="失败诊断">
      <header>
        <h3>失败诊断</h3>
        <small>按诊断码汇总</small>
      </header>
      {data.diagnoses.length ? (
        <ul>
          {data.diagnoses.map((row) => (
            <li key={row.code}>
              <div>
                <strong>{row.title}</strong>
                <b>{fmt(row.count)}</b>
              </div>
              <code>{row.code}</code>
              <progress
                aria-label={row.title + ' 占失败任务数'}
                max={Math.max(data.statuses.failed, row.count)}
                value={row.count}
              />
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">暂无失败诊断。</p>
      )}
    </section>
  )
}
