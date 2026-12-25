import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, ChevronDown, FileCode2, GitCompareArrows, ListChecks } from 'lucide-react'
import { useApi, type Repo, type Task, type Session, type RevisionDiff } from './api'
import { Busy, Dialog, Problem } from './ui'
import { canRevise, canRescope } from './TaskLifecycle'
import { validatePreview } from './ContextPreview'
import { Composer } from './Dialogs'
import { parseDiff } from './diff'
import { DiffFile } from './Code'

type HistoricalProps = {
  action: 'revise' | 'rescope'
  task: Task
  repo: Repo
  session: Session
  done: (child: Task) => void
  refresh: () => void
  close: () => void
}

export function HistoricalComposer({
  task,
  repo,
  session,
  done,
  refresh,
  close,
  action,
}: HistoricalProps) {
  const api = useApi()
  const rescope = action === 'rescope'
  const allowed =
    (rescope ? canRescope(task, session) : canRevise(task, session)) && task.repo_id === repo.id
  // Rehydrate the user's choices, never their previous authorization. If we
  // cannot recover the exact scope, do not fall back to sharing the whole repo.
  const initial = useQuery({
    enabled: allowed,
    queryKey: [
      'historical-scope',
      action,
      session.workspace,
      session.actor,
      task.id,
      task.context_digest,
      repo.id,
      repo.revision,
    ],
    queryFn: async ({ signal }) => {
      const previous = await api.taskContext(task.id, signal)
      const excluded = previous.excluded_paths
      const pinned = previous.pinned_paths ?? []
      if (
        previous.digest !== task.context_digest ||
        !Array.isArray(excluded) ||
        excluded.length >= repo.files.length ||
        excluded.some((path) => !repo.files.some((file) => file.path === path))
      ) {
        throw new Error('原任务的外发记录不匹配，未载入任何范围。请核对原任务后重试。')
      }
      validatePreview(previous, repo, excluded, pinned)
      return { excluded, pinned }
    },
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  })
  if (!allowed || initial.isPending || initial.error)
    return (
      <Dialog title={rescope ? '调整范围新建' : '发起返修'} close={close}>
        {!allowed ? (
          <p className="warning" role="status">
            {task.revision_id ? '已存在返修任务，请返回查看。' : '原任务状态或权限已变更，请返回核对。'}
          </p>
        ) : initial.error ? (
          <Problem error={initial.error} retry={() => initial.refetch()} />
        ) : (
          <Busy label="正在核对原任务外发范围" />
        )}
      </Dialog>
    )
  if (rescope)
    return (
      <Composer
        repo={repo}
        session={session}
        close={close}
        done={done}
        rescope={{ parent: task, ...initial.data }}
      />
    )
  return (
    <Composer
      repo={repo}
      session={session}
      close={close}
      done={done}
      revision={{ parent: task, refresh, ...initial.data }}
    />
  )
}

const statuses = {
  retained: ['保留', '两次提案结果相同'],
  added: ['新增', '仅本次涉及'],
  dropped: ['移除', '本次不再涉及'],
  modified: ['修改', '两次提案结果不同'],
}
type CompareProps = { task: Task; repo: Repo; patch?: string }
function matches(data: RevisionDiff, { task, repo, patch }: CompareProps) {
  return (
    !!data &&
    data.child_id === task.id &&
    data.parent_id === task.revision_of &&
    data.parent_id !== task.id &&
    task.repo_id === repo.id &&
    data.revision === repo.revision &&
    (!patch || data.current_sha256 === patch) &&
    (!task.review?.patch_sha256 || data.current_sha256 === task.review.patch_sha256) &&
    [data.prior_sha256, data.current_sha256].every(
      (s) => typeof s === 'string' && /^[a-f0-9]{64}$/.test(s),
    ) &&
    typeof data.omitted === 'boolean' &&
    typeof data.diff === 'string' &&
    Array.isArray(data.paths) &&
    data.paths.every((p) => !!p && typeof p.path === 'string' && Object.hasOwn(statuses, p.status))
  )
}
function Report({ data }: { data: RevisionDiff }) {
  const patches = data.omitted ? [] : parseDiff(data.diff)
  return (
    <div className="revision-report">
      <div className="rev-direction">
        <div>
          前次提案<code>{data.prior_sha256.slice(0, 12)}</code>
        </div>
        <ArrowRight size={17} />
        <div>
          本次提案<code>{data.current_sha256.slice(0, 12)}</code>
        </div>
      </div>
      <p>仅比较两个提案各自应用后的结果，不是相对仓库基线的补丁，不能用于交付。</p>
      <details className="scope-digest">
        <summary>
          完整版本与摘要
          <ChevronDown size={14} />
        </summary>
        <div>
          共同基线 <code>{data.revision}</code>
        </div>
        <div>
          前次补丁 SHA-256 <code>{data.prior_sha256}</code>
        </div>
        <div>
          本次补丁 SHA-256 <code>{data.current_sha256}</code>
        </div>
      </details>
      <section aria-label="文件变化">
        <h3>
          <ListChecks size={16} />
          文件变化 <small>{data.paths.length} 个文件</small>
        </h3>
        <div className="rev-paths" tabIndex={0}>
          {data.paths.map((item, i) => {
            const [label, detail] = statuses[item.status]
            return (
              <div key={i}>
                <FileCode2 size={15} />
                <code>{item.path}</code>
                <b className={item.status}>{label}</b>
                <span>{detail}</span>
              </div>
            )
          })}
          {!data.paths.length && <p>没有文件记录。</p>}
        </div>
      </section>
      <section aria-label="提案差异">
        <h3>
          <GitCompareArrows size={16} />
          提案差异
        </h3>
        {data.omitted ? (
          <p className="warning" role="status">
            差异内容已省略，请分别查看两次任务的代码变更。
          </p>
        ) : !data.diff ? (
          <p className="rev-equal" role="status">
            两次提案结果完全相同。
          </p>
        ) : patches.length ? (
          patches.map((file, i) => <DiffFile key={i} file={file} />)
        ) : (
          <pre className="panel fallback">{data.diff}</pre>
        )}
      </section>
    </div>
  )
}

function ComparisonDialog({ close, ...props }: CompareProps & { close: () => void }) {
  const api = useApi()
  const { task, repo } = props
  const query = useQuery({
    queryKey: ['revision-diff', task.id, task.revision_of, repo.id, repo.revision],
    queryFn: ({ signal }) => api.revisionDiff(task.id, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  return (
    <Dialog title="对比返修" large close={close}>
      {query.isPending || query.isFetching ? (
        <Busy label="正在读取提案差异" />
      ) : query.error || !matches(query.data, props) ? (
        <Problem
          error={query.error ?? new Error('提案记录与当前任务、快照或补丁不符，请刷新后重试。')}
          retry={() => query.refetch()}
        />
      ) : (
        <Report data={query.data} />
      )}
    </Dialog>
  )
}
export function RevisionComparison(props: CompareProps) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        className="link lineage"
        type="button"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        <GitCompareArrows size={15} />
        对比返修
      </button>
      {open && createPortal(<ComparisonDialog {...props} close={() => setOpen(false)} />, document.body)}
    </>
  )
}
