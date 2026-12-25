import { useEffect, useMemo, useRef, useState } from 'react'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Check,
  CheckCircle2,
  ChevronDown,
  CornerDownRight,
  MessageSquarePlus,
  MessagesSquare,
  RefreshCw,
  Reply,
} from 'lucide-react'
import {
  useApi,
  type Anchor,
  type Thread,
  type ThreadSet,
  type ThreadAction,
  type Session,
  type Task,
} from './api'
import { stamp, roleName, Problem } from './ui'
import type { Row } from './diff'

const anchorKey = ({ path, side, line }: Anchor) => JSON.stringify([path, side, line])
const location = ({ path, side, line }: Anchor) => path + (side === 'old' ? ' 旧行 ' : ' 新行 ') + line
const cardId = (id: string) => 'thread-' + id
const keyFor = (task: Task) => ['threads', task.id]
const hasDiscussion = (task: Task) =>
  !!task.diff && ['pending_review', 'approved', 'rejected'].includes(task.status)
function newest(previous: ThreadSet | undefined, incoming: ThreadSet) {
  return previous &&
    previous.patch_sha256 === incoming.patch_sha256 &&
    previous.revision > incoming.revision
    ? previous
    : incoming
}

export function useThreads(task: Task, visible = true) {
  const api = useApi()
  const key = keyFor(task)
  const writing = useIsMutating({ mutationKey: key }) > 0
  const enabled = visible && hasDiscussion(task)
  const query = useQuery({
    queryKey: key,
    enabled: enabled && !writing,
    queryFn: ({ signal }) => api.threads(task.id, signal),
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: task.status === 'pending_review' ? 30000 : false,
    structuralSharing: (old, next) => newest(old as ThreadSet | undefined, next as ThreadSet),
  })
  const unresolved = query.data?.threads.filter((t) => !t.resolved_at).length ?? 0
  return { query, writing, enabled, unresolved }
}

function jump(id: string) {
  const card = document.getElementById(cardId(id))
  if (!card) return
  const file = card.closest('details')
  if (file) file.open = true
  card.focus({ preventScroll: true })
  card.scrollIntoView?.({ block: 'center', inline: 'nearest' })
}

function Editor({
  reply,
  disabled,
  submit,
  cancel,
  busy,
}: {
  reply: boolean
  disabled: boolean
  busy: boolean
  submit: (body: string) => void
  cancel: () => void
}) {
  const [text, setText] = useState('')
  const body = text.trim()
  const blocked = disabled || !body || body.length > 1000
  return (
    <form
      className="thread-editor"
      onSubmit={(event) => {
        event.preventDefault()
        if (!blocked) submit(body)
      }}
    >
      <textarea
        autoFocus
        required
        rows={3}
        maxLength={1000}
        aria-label={reply ? '回复内容' : '讨论内容'}
        placeholder={
          reply ? '说明处理结果或给出依据，仅可回复一次…' : '指出这一行的问题或需要确认的细节…'
        }
        value={text}
        disabled={busy}
        onChange={(event) => setText(event.target.value)}
      />
      <footer>
        <small>{text.length} / 1000</small>
        <button className="btn" type="button" disabled={busy} onClick={cancel}>
          取消
        </button>
        <button className="btn primary" disabled={blocked}>
          {busy ? '提交中…' : reply ? '提交回复' : '发布讨论'}
        </button>
      </footer>
    </form>
  )
}

function History({ item }: { item: Thread }) {
  return (
    <>
      <header>
        <strong>{location(item)}</strong>
        {item.resolved_at ? (
          <span className="thread-done">
            <CheckCircle2 size={14} />
            已解决
          </span>
        ) : (
          <span>{item.messages.length === 1 ? '待发起人回复' : '待评审人确认'}</span>
        )}
      </header>
      {item.messages.map((m, i) => (
        <div key={i} className="thread-message">
          <div>
            {i > 0 && <CornerDownRight size={14} />}
            <b>{m.actor}</b>
            <small>{roleName[m.role]}</small>
            <time dateTime={m.at}>{stamp(m.at)}</time>
          </div>
          <p dir="auto">{m.body}</p>
        </div>
      ))}
      {item.resolved_at && (
        <p className="thread-resolver">
          {item.resolved_by} 已解决 · {stamp(item.resolved_at)}
        </p>
      )}
    </>
  )
}

type Draft = { key: string; reply?: string; digest: string }
export function useDiscussion(task: Task, session: Session, visible: boolean, threadId?: string) {
  const client = useQueryClient()
  const api = useApi()
  const { query, writing, enabled, unresolved } = useThreads(task, visible)
  const key = keyFor(task)
  const { data } = query
  const located = useRef<string | undefined>(undefined)
  const anchor = enabled ? threadId : undefined
  const present = data?.threads.some((item) => item.id === anchor)
  // Navigate exactly once; a later refresh must not steal focus from a draft.
  useEffect(() => {
    if (!anchor || !present) {
      located.current = undefined
      return
    }
    if (located.current === anchor || query.isError) return
    jump(anchor)
    located.current = anchor
  }, [anchor, present, query.isError])
  const missing = anchor && data && !present && !query.isFetching && !query.isError
  const [expanded, setExpanded] = useState(false)
  const [editor, setEditor] = useState<Draft>()
  const action = useMutation({
    mutationKey: key,
    mutationFn: ({ snapshot, change }: { snapshot: ThreadSet; change: ThreadAction; target: string }) =>
      api.updateThreads(task.id, snapshot, change),
    onMutate: () => client.cancelQueries({ queryKey: key }),
    onSuccess: async (response) => {
      await client.cancelQueries({ queryKey: key })
      client.setQueryData<ThreadSet>(key, (old) => newest(old, response))
      setEditor(undefined)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['events', task.id] })
    },
    onError: () => {
      // Also recover an uncertain POST where the server already committed the change.
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['task', task.repo_id, task.id] })
      void client.invalidateQueries({ queryKey: ['tasks'] })
    },
  })
  const byLine = useMemo(() => {
    const map = new Map<string, Thread[]>()
    for (const item of data?.threads ?? []) {
      const k = anchorKey(item)
      const list = map.get(k) ?? []
      list.push(item)
      map.set(k, list)
    }
    return map
  }, [data])
  if (!enabled) return {}
  const locked = task.status !== 'pending_review'
  const reviewer = !locked && session.role === 'reviewer' && session.actor !== task.requested_by
  const owner = !locked && session.role === 'developer' && session.actor === task.requested_by
  const busy = action.isPending || writing
  const blocked = busy || !data || query.isError || query.isFetching
  const draft = !locked && editor?.digest === data?.patch_sha256 ? editor : undefined
  const count = data?.threads.length ?? 0
  const explain = locked
    ? '评审已结束，讨论记录只读。'
    : reviewer
      ? '点击增删行号旁的对话图标发起讨论。任务发起人回复后，评审人可标记解决。'
      : owner
        ? '评审人可在增删行发起讨论。作为任务发起人，你可在每条讨论中回复一次，由评审人确认解决。'
        : '当前身份只读。独立评审人可发起和解决讨论，任务发起人可回复。'
  function edit(next?: Draft) {
    action.reset()
    setEditor(next)
  }
  function send(target: string, change: ThreadAction) {
    if (!blocked && data && !locked) action.mutate({ target, change, snapshot: data })
  }
  function inlineError(target: string) {
    return action.error && action.variables?.target === target ? <Problem error={action.error} /> : null
  }
  const tools = (
    <div className="thread-tools">
      <button
        aria-expanded={expanded}
        aria-label="评审讨论"
        onClick={() => setExpanded(!expanded)}
        title={explain}
        className={unresolved ? 'open-threads' : ''}
      >
        <MessagesSquare size={15} />
        讨论 {data ? (unresolved ? unresolved + ' 待解决' : count) : '…'}
        <ChevronDown size={13} />
      </button>
      <button
        aria-label="刷新讨论"
        title="刷新讨论"
        onClick={() => query.refetch()}
        disabled={busy || query.isFetching}
      >
        <RefreshCw size={14} className={query.isFetching ? 'spin' : ''} />
      </button>
    </div>
  )
  const summary =
    expanded || missing || query.error || action.error || (reviewer && count >= 50) ? (
      <div className="panel thread-index" aria-label="评审讨论索引">
        {missing && <p role="status">未找到指定讨论，请刷新讨论列表或核对链接。</p>}
        {query.error && <Problem error={query.error} retry={() => query.refetch()} />}
        {action.error && (
          <p role="status" className="warning">
            讨论更新未确认。请核对最新记录后再操作。{action.error.message}
          </p>
        )}
        {reviewer && count >= 50 && <p>本次评审已达到 50 条讨论上限，仍可处理已有讨论。</p>}
        {expanded && (
          <>
            <p>{explain}</p>
            {data && (
              <small>
                共 {count} 条讨论 · {unresolved} 条待解决
              </small>
            )}
            {data?.threads.map((t) => (
              <button key={t.id} onClick={() => jump(t.id)} aria-label={'定位讨论 ' + location(t)}>
                <span>{location(t)}</span>
                <span className="ellipsis">{t.messages[0]?.body}</span>
                <small>{t.resolved_at ? '已解决' : '待解决'}</small>
              </button>
            ))}
          </>
        )}
      </div>
    ) : null

  function annotate(path: string, row: Row) {
    if (!data || (row.kind !== 'add' && row.kind !== 'remove')) return
    const anchor: Anchor =
      row.kind === 'add'
        ? { path, side: 'new', line: row.after! }
        : { path, side: 'old', line: row.before! }
    const k = anchorKey(anchor)
    const all = byLine.get(k) ?? []
    const open = all.find((t) => !t.resolved_at)
    const canStart = reviewer && !open && count < 50
    if (!canStart && !all.length) return
    const composing = canStart && draft?.key === k && !draft.reply
    const target = open ?? all.at(-1)
    const label = (canStart ? '发起讨论 ' : '查看讨论 ') + location(anchor)
    const control = (
      <button
        className={'thread-anchor ' + (open ? 'unresolved' : all.length ? 'resolved' : '')}
        title={label}
        aria-label={label}
        aria-expanded={canStart ? composing : undefined}
        disabled={canStart && busy}
        onClick={() =>
          canStart
            ? edit(composing ? undefined : { key: k, digest: data.patch_sha256 })
            : target && jump(target.id)
        }
      >
        {canStart ? (
          <MessageSquarePlus size={15} />
        ) : open ? (
          <MessagesSquare size={15} />
        ) : (
          <Check size={15} />
        )}
      </button>
    )
    const content = (all.length > 0 || composing) && (
      <div className="thread-row">
        {all.map((item) => {
          const canReply = owner && !item.resolved_at && item.messages.length === 1
          const canResolve = reviewer && !item.resolved_at && item.messages.length > 1
          return (
            <section
              className="thread-card"
              tabIndex={-1}
              id={cardId(item.id)}
              key={item.id}
              aria-label={'行讨论 ' + location(item)}
            >
              <History item={item} />
              {!item.resolved_at && locked && <small>评审已结束 · 只读</small>}
              {canReply &&
                (draft?.reply === item.id ? (
                  <Editor
                    reply
                    busy={busy}
                    disabled={blocked}
                    submit={(body) => send(item.id, { action: 'reply', id: item.id, body })}
                    cancel={() => edit()}
                  />
                ) : (
                  <button
                    className="btn"
                    disabled={busy}
                    onClick={() => edit({ key: k, reply: item.id, digest: data.patch_sha256 })}
                  >
                    <Reply size={14} />
                    回复讨论
                  </button>
                ))}
              {canResolve && (
                <button
                  className="btn"
                  disabled={blocked}
                  onClick={() => send(item.id, { action: 'resolve', id: item.id })}
                >
                  <CheckCircle2 size={14} />
                  解决讨论
                </button>
              )}
              {inlineError(item.id)}
            </section>
          )
        })}
        {composing && (
          <section className="thread-card">
            <header>
              <strong>{location(anchor)}</strong>
              <span>新讨论</span>
            </header>
            <Editor
              reply={false}
              disabled={blocked}
              busy={busy}
              submit={(body) => send(k, { action: 'create', anchor, body })}
              cancel={() => edit()}
            />
            {inlineError(k)}
          </section>
        )}
      </div>
    )
    return { control, content }
  }
  return { tools, summary, annotate, patch: data?.patch_sha256 }
}
