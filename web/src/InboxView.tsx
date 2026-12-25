import './inbox.css'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowUpRight,
  BookMarked,
  CheckCheck,
  ChevronLeft,
  ChevronRight,
  ChevronsUpDown,
  CircleCheckBig,
  Clock3,
  ClipboardCheck,
  Inbox,
  MessagesSquare,
  RefreshCw,
  Reply,
  RotateCcw,
  UserRound,
} from 'lucide-react'
import {
  useApi,
  type Session,
  type Repo,
  type InboxKind,
  type InboxItem,
  type InboxPage,
  type InboxFilter,
} from './api'
import { Busy, Problem, roleName, stamp } from './ui'

const categories = {
  all: { title: '全部待办', icon: Inbox, note: '当前身份可处理的任务' },
  review: { title: '待评审', icon: ClipboardCheck, note: '没有未解决的讨论' },
  resolve: { title: '待解决', icon: CheckCheck, note: '作者已答复，需确认结论' },
  reply: { title: '待回复', icon: Reply, note: '评审人正在等待答复' },
  revise: { title: '待返修', icon: RotateCcw, note: '驳回后可改写需求重新提交' },
}
type Props = {
  session: Session
  repo?: Repo
  params: URLSearchParams
  change: (next: { scope: 'workspace' | 'repository'; kind: InboxFilter['kind'] }) => void
  visit: (item: InboxItem) => void
  account: () => void
}
const choices: Record<Session['role'], InboxKind[]> = {
  reviewer: ['review', 'resolve'],
  developer: ['reply', 'revise'],
}
const natural = (n: number) => Number.isSafeInteger(n) && n >= 0
function validId(id: string) {
  return (
    typeof id === 'string' &&
    id.length > 0 &&
    id.length <= 200 &&
    id !== '.' &&
    id !== '..' &&
    !/[\\/]/.test(id)
  )
}
function validate(page: InboxPage, filter: InboxFilter, session: Session) {
  const reviewer = session.role === 'reviewer'
  const valid =
    page &&
    page.counts &&
    choices[session.role].every((kind) => natural(page.counts[kind])) &&
    Array.isArray(page.items) &&
    page.items.length <= 10 &&
    page.items.every(
      (row) =>
        row &&
        validId(row.task_id) &&
        validId(row.repo_id) &&
        typeof row.repo_name === 'string' &&
        typeof row.requested_by === 'string' &&
        (row.mode === 'demo' || row.mode === 'remote' || row.mode === 'external') &&
        choices[session.role].includes(row.kind) &&
        (reviewer ? row.requested_by !== session.actor : row.requested_by === session.actor) &&
        (!filter.repo_id || row.repo_id === filter.repo_id) &&
        (filter.kind === 'all' || filter.kind === row.kind) &&
        (row.kind === 'reply' || row.kind === 'resolve'
          ? !!row.thread_id && typeof row.thread_id === 'string'
          : row.thread_id === null) &&
        natural(row.reply_count) &&
        natural(row.resolve_count) &&
        Number.isFinite(Date.parse(row.created_at)) &&
        Number.isFinite(Date.parse(row.updated_at)),
    ) &&
    new Set(page.items.map((row) => row.task_id)).size === page.items.length &&
    (page.next_cursor === null ||
      (typeof page.next_cursor === 'string' &&
        page.next_cursor.length > 0 &&
        page.next_cursor !== filter.cursor))
  if (!valid) throw new Error('收件箱记录与当前身份或筛选范围不一致，请刷新后重试。')
  return page
}
function date(text: string) {
  return new Date(text).toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })
}
function Row({ entry, index, visit }: { entry: InboxItem; index: number; visit: Props['visit'] }) {
  const category = categories[entry.kind]
  const Icon = category.icon
  const count = entry.kind === 'resolve' ? entry.resolve_count : entry.reply_count
  const id = 'inbox-item-' + index
  return (
    <li>
      <button
        className={'in-row ' + entry.kind}
        onClick={() => visit(entry)}
        aria-label={'打开任务 ' + entry.task_id}
        aria-describedby={id}
      >
        <span id={id} className="in-data">
          <span className="in-repo">
            <strong className="ellipsis" title={entry.repo_name}>
              {entry.repo_name}
            </strong>
            <small>
              <code title={entry.task_id}>#{entry.task_id.slice(0, 8)}</code>
              {entry.mode === 'external'
                ? '外部补丁'
                : entry.mode === 'remote'
                  ? '远程 Agent'
                  : '示例回放'}
            </small>
          </span>
          <span className="in-actor ellipsis" title={entry.requested_by}>
            <UserRound size={13} />
            {entry.requested_by}
          </span>
          <span className="in-reason">
            <b>
              <Icon size={14} />
              {category.title}
            </b>
            {entry.thread_id && (
              <small>
                <MessagesSquare size={12} />
                {count} 条讨论
              </small>
            )}
          </span>
          <time
            dateTime={entry.created_at}
            title={'创建 ' + date(entry.created_at) + ' · 更新 ' + date(entry.updated_at)}
          >
            {stamp(entry.created_at)}
          </time>
          <span className="in-action">
            {entry.thread_id ? '定位讨论' : entry.kind === 'review' ? '查看变更' : '查看意见'}
            <ArrowUpRight size={14} />
          </span>
        </span>
      </button>
    </li>
  )
}

export function InboxView(props: Props) {
  const { params, session, repo } = props
  const requested = params.get('kind') as InboxKind
  const kind = choices[session.role].includes(requested) ? requested : 'all'
  const local = params.get('scope') === 'repository'
  return (
    <Queue
      key={JSON.stringify([kind, local, local && repo?.id, session.role, session.actor])}
      {...props}
      kind={kind}
      local={local}
    />
  )
}
function Queue({
  session,
  repo,
  account,
  change,
  visit,
  kind,
  local,
}: Props & { kind: InboxFilter['kind']; local: boolean }) {
  const api = useApi()
  // Keep opaque pagination tokens in this view only, never in a shareable URL.
  const [cursors, setCursors] = useState<string[]>([])
  const filter: InboxFilter = {
    kind,
    ...(local && repo && { repo_id: repo.id }),
    cursor: cursors.at(-1),
  }
  const disabled = local && !repo
  const result = useQuery({
    queryKey: ['inbox', session.workspace, session.actor, session.role, filter],
    queryFn: async ({ signal }) => validate(await api.inbox(filter, signal), filter, session),
    enabled: !disabled,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchInterval: false,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  })
  const { isFetching } = result
  const page = !result.error && !disabled ? result.data : undefined
  const next = page?.next_cursor
  const kinds: InboxFilter['kind'][] = ['all', ...choices[session.role]]
  const total = page ? choices[session.role].reduce((sum, k) => sum + page.counts[k], 0) : 0
  function turn(updated: string[]) {
    setCursors(updated)
    window.scrollTo(0, 0)
  }
  return (
    <article className="inbox">
      <header>
        <div>
          <h1>评审收件箱</h1>
          <p>
            <span>{roleName[session.role]}</span>
            <strong className="ellipsis" title={session.actor}>
              {session.actor}
            </strong>
            {session.demo && (
              <button className="link" aria-label="切换收件箱身份" onClick={account}>
                切换身份
                <ChevronsUpDown size={13} />
              </button>
            )}
          </p>
        </div>
        <div className="in-tools">
          <div role="group" aria-label="快照范围">
            <button aria-pressed={!local} onClick={() => change({ scope: 'workspace', kind })}>
              全部快照
            </button>
            <button
              aria-pressed={local}
              disabled={!repo}
              title={repo?.name}
              onClick={() => change({ scope: 'repository', kind })}
            >
              当前快照
            </button>
          </div>
          <button
            className="btn"
            aria-label="刷新收件箱"
            disabled={disabled || isFetching}
            onClick={() => result.refetch()}
          >
            <RefreshCw size={15} className={isFetching ? 'spin' : ''} />
            刷新
          </button>
        </div>
      </header>
      <nav className="in-filters" aria-label="待办类别">
        {kinds.map((key) => {
          const { title, icon: Icon, note } = categories[key]
          const count = key === 'all' ? total : page?.counts[key]
          return (
            <button
              key={key}
              className={key}
              aria-label={title}
              aria-describedby={'in-filter-' + key}
              aria-pressed={kind === key}
              onClick={() => change({ scope: local ? 'repository' : 'workspace', kind: key })}
            >
              <span>
                <Icon size={16} />
                {title}
              </span>
              <span id={'in-filter-' + key}>
                <strong>{page ? count?.toLocaleString('zh-CN') : '—'}</strong>
                <small>{note}</small>
              </span>
            </button>
          )
        })}
      </nav>
      <section className="panel in-list" aria-label="待办任务" aria-busy={isFetching}>
        <header>
          <h3>
            <BookMarked size={16} />
            <span className="ellipsis">{local ? repo?.name || '未选择快照' : session.workspace}</span>
          </h3>
          <small>
            <Clock3 size={13} />
            最早创建优先
          </small>
        </header>
        {disabled ? (
          <div className="in-empty">请选择快照或切换至全部快照。</div>
        ) : result.error ? (
          <Problem error={result.error} retry={() => result.refetch()} />
        ) : isFetching || !page ? (
          <Busy label="正在读取待办" />
        ) : page.items.length ? (
          <>
            <div className="in-data in-columns" aria-hidden="true">
              <span>快照 / 任务</span>
              <span>发起人</span>
              <span>待办类别</span>
              <span>创建时间</span>
              <span />
            </div>
            <ol>
              {page.items.map((entry, i) => (
                <Row key={entry.task_id} entry={entry} index={i} visit={visit} />
              ))}
            </ol>
          </>
        ) : (
          <div className="in-empty" role="status">
            <CircleCheckBig size={25} />
            <h3>
              {cursors.length
                ? '本页已无待办'
                : '暂无' + (kind === 'all' ? '待办' : categories[kind].title) + '任务'}
            </h3>
            <p>
              {cursors.length
                ? '待办可能已被处理，请返回上一页或刷新。'
                : kind === 'revise' && (!session.remote_enabled || session.demo)
                  ? '仅启用远程模型的团队空间支持返修。'
                  : kind !== 'all'
                    ? '可切换至全部待办查看其他类别。'
                    : session.role === 'developer'
                      ? '你发起的任务有讨论待回复或可返修时，会显示在这里。'
                      : '其他人发起的任务等待评审或确认答复时，会显示在这里。'}
            </p>
          </div>
        )}
        <footer>
          <span aria-live="polite">
            第 {cursors.length + 1} 页{page && !isFetching && ' · ' + page.items.length + ' 项'}
          </span>
          <div>
            <button
              className="btn"
              disabled={isFetching || !cursors.length}
              onClick={() => turn(cursors.slice(0, -1))}
            >
              <ChevronLeft size={14} />
              上一页
            </button>
            <button
              className="btn"
              disabled={isFetching || !next || cursors.includes(next)}
              onClick={() => next && turn([...cursors, next])}
            >
              下一页
              <ChevronRight size={14} />
            </button>
          </div>
        </footer>
      </section>
    </article>
  )
}
