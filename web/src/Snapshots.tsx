import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient, useQueries } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  FileCode2,
  FolderGit2,
  GitCompareArrows,
  GitFork,
  GitPullRequest,
  Layers,
  Plus,
  RefreshCw,
} from 'lucide-react'
import {
  useApi,
  type Derivation,
  type Repo,
  type Session,
  type Task,
  type Snapshot,
  type GeneratedSnapshot,
} from './api'
import { Busy, Dialog, Problem, stamp } from './ui'
import { Composer } from './Dialogs'

export type SnapshotNav = {
  compare: (edge: Derivation) => void
  task: (edge: Derivation) => void
  browse: (id: string) => void
  created: (task: Task) => void
}

// A historical task or comparison may refer to snapshots outside the recent list.
// Do not request anything on the ordinary unpinned landing page.
export function usePinnedRepos(list: Repo[] | undefined, ids: (string | null)[]) {
  const api = useApi()
  const missing = list
    ? [...new Set(ids)].filter((id): id is string => !!id && !list.some((r) => r.id === id))
    : []
  const requests = useQueries({
    queries: missing.map((id) => ({
      queryKey: ['repo', id],
      staleTime: Infinity,
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        if (id.length > 200 || id === '.' || id === '..' || /[\\/]/.test(id))
          throw new Error('无效的仓库标识。')
        const repo = await api.repo(id, signal)
        if (repo.id !== id) throw new Error('仓库与请求的标识不一致。')
        return repo
      },
    })),
  })
  return {
    available: [...(list ?? []), ...requests.flatMap((r) => (r.data ? [r.data] : []))],
    pending: requests.some((r) => r.isPending),
    error: requests.find((r) => r.error)?.error,
    retry: () =>
      requests.forEach((r) => {
        if (r.error) void r.refetch()
      }),
  }
}

function validate(snapshot: Snapshot, task: Task, repo: Repo) {
  const { repo: head, derivation: d } = snapshot
  if (!d && !head) return snapshot
  if (
    !d ||
    !head ||
    d.task_id !== task.id ||
    d.base_id !== repo.id ||
    d.base_revision !== repo.revision ||
    d.head_id !== head.id ||
    head.sample ||
    d.head_revision !== head.revision ||
    d.head_id === repo.id ||
    (task.review?.patch_sha256 && d.patch_sha256 !== task.review.patch_sha256)
  ) {
    throw new Error('生成结果与当前任务或审批记录不一致，请刷新核对。')
  }
  return snapshot
}

function PathList({ paths }: { paths: string[] }) {
  return (
    <details className="derived-paths">
      <summary>{paths.length} 个变更文件</summary>
      <ul>
        {paths.map((path) => (
          <li key={path}>
            <FileCode2 size={13} />
            <code>{path}</code>
          </li>
        ))}
      </ul>
    </details>
  )
}
export function SnapshotCard({
  task,
  repo,
  session,
  nav,
}: {
  task: Task
  repo: Repo
  session: Session
  nav: SnapshotNav
}) {
  const api = useApi()
  const client = useQueryClient()
  const digest = task.review?.patch_sha256
  const eligible =
    session.role === 'developer' &&
    session.actor === task.requested_by &&
    !!digest &&
    task.status === 'approved' &&
    repo.id === task.repo_id
  const [confirmation, setConfirmation] = useState<{ revision: string; digest: string }>()
  const [compose, setCompose] = useState(false)
  const key = ['snapshot', task.id, repo.id, repo.revision, digest]
  const query = useQuery({
    queryKey: key,
    queryFn: async ({ signal }) => validate(await api.snapshot(task.id, signal), task, repo),
    enabled: task.status === 'approved',
    staleTime: 0,
    // A committed immutable result cannot go back to "not generated".
    structuralSharing: (old, fresh) =>
      (old as Snapshot | undefined)?.repo && !(fresh as Snapshot).repo ? old : fresh,
  })
  const generate = useMutation({
    retry: false,
    networkMode: 'always',
    mutationFn: async ({ revision, digest }: { revision: string; digest: string }) => {
      const result = await api.derive(task.id, revision, digest)
      if (!result.repo || !result.derivation) throw new Error('未返回新快照，请刷新核对。')
      validate(result, task, repo)
      return result
    },
    onMutate: () => client.cancelQueries({ queryKey: key }),
    onSuccess: async (result: GeneratedSnapshot) => {
      await Promise.all([
        client.cancelQueries({ queryKey: key }),
        client.cancelQueries({ queryKey: ['repos'] }),
      ])
      client.setQueryData(key, result)
      client.setQueryData(['repo', result.repo.id], result.repo)
      client.setQueryData<Repo[]>(['repos'], (old = []) => [
        result.repo,
        ...old.filter((r) => r.id !== result.repo.id),
      ])
      void client.invalidateQueries({ queryKey: ['repos'] })
      void client.invalidateQueries({ queryKey: ['lineage', repo.id] })
      void client.invalidateQueries({ queryKey: ['events', task.id] })
      setConfirmation(undefined)
    },
    onError: () => {
      // Check for a committed result before the user retries an uncertain response.
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['task', repo.id, task.id] })
      void client.invalidateQueries({ queryKey: ['tasks'] })
      void client.invalidateQueries({ queryKey: ['repos'] })
    },
  })
  const result = query.data
  const generated = result?.derivation
  useEffect(() => {
    if (result?.repo) client.setQueryData(['repo', result.repo.id], result.repo)
  }, [client, result])
  const followUp = !session.demo && session.remote_enabled && session.role === 'developer'
  const close = () => setConfirmation(undefined)
  const changed =
    confirmation && (confirmation.revision !== repo.revision || confirmation.digest !== digest)
  const disabled = !!changed || query.isFetching || query.isError || generate.isPending || !eligible
  return (
    <>
      <section className="panel snapshot-card" aria-label="派生快照">
        <header>
          <h3>
            <Layers size={16} />
            派生快照
          </h3>
          <button
            className="icon-btn"
            title="刷新派生快照"
            aria-label="刷新派生快照"
            disabled={query.isFetching || generate.isPending}
            onClick={() => query.refetch()}
          >
            <RefreshCw size={15} className={query.isFetching ? 'spin' : ''} />
          </button>
        </header>
        {query.isPending ? (
          <Busy label="正在核对快照" />
        ) : query.isError ? (
          <Problem error={query.error} retry={() => query.refetch()} />
        ) : generated ? (
          <>
            <div className="snapshot-result" role="status">
              <CheckCircle2 size={16} />
              <strong>{generated.head_name}</strong>
              <code title={generated.head_revision}>{generated.head_revision.slice(0, 10)}</code>
            </div>
            <small>
              {generated.created_by} · {stamp(generated.created_at)}
            </small>
            <PathList paths={generated.changed_paths} />
            <div className="snapshot-actions">
              <button className="btn primary" onClick={() => nav.compare(generated)}>
                <GitCompareArrows size={15} />
                对比生成结果
              </button>
              <button className="btn" onClick={() => nav.browse(generated.head_id)}>
                <FolderGit2 size={15} />
                浏览新快照
              </button>
              {followUp && (
                <button className="link" onClick={() => setCompose(true)}>
                  <Plus size={15} />
                  新建后续任务
                </button>
              )}
            </div>
            {session.demo && <small>新快照可浏览和对比，不支持示例回放。</small>}
          </>
        ) : !digest ? (
          <p>历史审批未记录补丁摘要，仅可下载交付物。</p>
        ) : eligible ? (
          <>
            <p>将批准的变更应用到新的只读快照，原仓库保持不变。</p>
            <button
              className="btn primary"
              disabled={disabled}
              onClick={() => {
                generate.reset()
                setConfirmation({ revision: repo.revision, digest })
              }}
            >
              <GitFork size={15} />
              生成新快照
            </button>
          </>
        ) : (
          <p>
            仅发起任务的开发者 {task.requested_by} 可以生成。
            {session.demo && session.role === 'reviewer'
              ? '可在左侧身份菜单切换为开发者。'
              : '生成后可以在此查看结果。'}
          </p>
        )}
      </section>
      {confirmation && !generated && (
        <Dialog title="生成新快照" close={close} busy={generate.isPending}>
          <div className="snapshot-confirm">
            <p>以此仓库为基线，应用已批准的补丁，另存为新的只读仓库快照。</p>
            <dl>
              <div>
                <dt>基线</dt>
                <dd>
                  {repo.name} · <code>{confirmation.revision}</code>
                </dd>
              </div>
              <div>
                <dt>补丁 SHA-256</dt>
                <dd>
                  <code>{confirmation.digest}</code>
                </dd>
              </div>
              <div>
                <dt>评审人</dt>
                <dd>{task.review?.actor}</dd>
              </div>
            </dl>
            <p>不会覆盖原快照，不执行 Git 操作或调用模型。每个任务仅生成一份，重复确认返回同一结果。</p>
            {session.demo && <p className="hint">派生快照不支持示例回放。</p>}
            {changed && <p className="warning">审批或基线已更新，请关闭后重新核对。</p>}
            {generate.error && <Problem error={generate.error} />}
            {query.error && <Problem error={query.error} retry={() => query.refetch()} />}
            <footer>
              <button className="btn" disabled={generate.isPending} onClick={close}>
                取消
              </button>
              <button
                className="btn primary"
                disabled={disabled}
                onClick={() => generate.mutate(confirmation)}
              >
                {generate.isPending ? '正在生成…' : '确认生成'}
              </button>
            </footer>
          </div>
        </Dialog>
      )}
      {compose && followUp && result?.repo && (
        <Composer
          repo={result.repo}
          session={session}
          close={() => setCompose(false)}
          done={nav.created}
        />
      )}
    </>
  )
}

function Relatives({
  items,
  ancestors = false,
  truncated,
  nav,
}: {
  items: Derivation[]
  ancestors?: boolean
  truncated: boolean
  nav: SnapshotNav
}) {
  const heading = ancestors ? '上游来源' : '直接下游'
  return (
    <section className="relative-list" aria-label={heading}>
      <h3>
        {heading}
        <small>{ancestors ? '从最近的父快照开始' : '仅显示直接生成的新快照'}</small>
      </h3>
      {!items.length ? (
        <p>{ancestors ? '没有上游快照。' : '尚未从此快照生成新版本。'}</p>
      ) : (
        <ol>
          {items.slice(0, 20).map((edge) => {
            const id = ancestors ? edge.base_id : edge.head_id
            const name = ancestors ? edge.base_name : edge.head_name
            const revision = ancestors ? edge.base_revision : edge.head_revision
            return (
              <li key={edge.task_id}>
                <button className="link" onClick={() => nav.browse(id)} aria-label={'浏览快照 ' + name}>
                  {name}
                  <ArrowUpRight size={14} />
                </button>
                <code title={revision}>{revision.slice(0, 10)}</code>
                <div className="relation-edge">
                  <span>{edge.base_name}</span>
                  <ArrowRight size={13} />
                  <span>{edge.head_name}</span>
                </div>
                <small>
                  {edge.created_by} · {stamp(edge.created_at)}
                </small>
                <PathList paths={edge.changed_paths} />
                <div className="relation-buttons">
                  <button
                    aria-label={'查看源任务 #' + edge.task_id.slice(0, 8)}
                    onClick={() => nav.task(edge)}
                  >
                    <GitPullRequest size={14} />
                    源任务 #{edge.task_id.slice(0, 8)}
                  </button>
                  <button aria-label={'对比快照 ' + edge.head_name} onClick={() => nav.compare(edge)}>
                    <GitCompareArrows size={14} />
                    对比快照
                  </button>
                </div>
              </li>
            )
          })}
        </ol>
      )}
      {(truncated || items.length > 20) && <p className="warning">{heading}仅展示前 20 条记录。</p>}
    </section>
  )
}
export function LineagePanel({ repo, nav }: { repo: Repo; nav: SnapshotNav }) {
  const api = useApi()
  const query = useQuery({
    queryKey: ['lineage', repo.id],
    queryFn: ({ signal }) => api.lineage(repo.id, signal),
    staleTime: 0,
  })
  return (
    <section className="panel lineage-panel" aria-label="快照关系">
      <header>
        <h3>
          <GitFork size={16} />
          快照关系
        </h3>
        <button
          className="icon-btn"
          title="刷新快照关系"
          aria-label="刷新快照关系"
          disabled={query.isFetching}
          onClick={() => query.refetch()}
        >
          <RefreshCw size={15} className={query.isFetching ? 'spin' : ''} />
        </button>
      </header>
      {query.isPending ? (
        <Busy />
      ) : query.isError ? (
        <Problem error={query.error} retry={() => query.refetch()} />
      ) : (
        <div className="lineage-stacks">
          <Relatives
            ancestors
            items={query.data.ancestors}
            truncated={query.data.ancestors_truncated}
            nav={nav}
          />
          <Relatives items={query.data.children} truncated={query.data.children_truncated} nav={nav} />
        </div>
      )}
    </section>
  )
}
