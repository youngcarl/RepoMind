import { useQuery } from '@tanstack/react-query'
import { useApi, type Repo, type Task } from './api'
import { parseDiff, patchDigest } from './diff'
import { ChangeGate } from './ChangeGate'
import { validGate } from './intake'
import { Busy, Problem } from './ui'

export default function PolicyReview({ task, repo, patch }: { task: Task; repo: Repo; patch?: string }) {
  const api = useApi()
  const query = useQuery({
    queryKey: ['current-policy', repo.id, repo.revision, task.id],
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    queryFn: async ({ signal }) => {
      const gate = await api.currentGate(task.id, signal)
      const digest = await patchDigest(task.diff)
      const paths = parseDiff(task.diff).map((f) => f.path)
      if (
        task.repo_id !== repo.id ||
        !paths.length ||
        !validGate(gate, paths) ||
        gate.base_revision !== repo.revision ||
        gate.patch_sha256 !== digest ||
        (task.review?.base_revision && task.review.base_revision !== gate.base_revision) ||
        (task.review?.patch_sha256 && task.review.patch_sha256 !== digest)
      )
        throw new Error('当前报告与仓库或补丁不一致，请刷新任务。')
      return { gate, diff: task.diff }
    },
  })
  if (query.isFetching || query.isPending) return <Busy label="正在按当前策略复查" />
  if (query.error) return <Problem error={query.error} retry={() => query.refetch()} />
  const { gate, diff } = query.data
  if (task.diff !== diff || (patch && patch !== gate.patch_sha256))
    return <Problem error={new Error('讨论或补丁已变化，请刷新任务。')} />
  return (
    <div className="intake-report">
      <p className="hint">
        按当前规则检查同一份补丁，不执行代码。复查不会覆盖送审时的记录，也不会改变审批状态。
      </p>
      <ChangeGate gate={gate} />
      <details className="intake-evidence">
        <summary>查看策略与补丁摘要</summary>
        <dl>
          <div>
            <dt>当前策略</dt>
            <dd>
              <code>{gate.policy_digest}</code>
            </dd>
          </div>
          <div>
            <dt>补丁</dt>
            <dd>
              <code>{gate.patch_sha256}</code>
            </dd>
          </div>
          <div>
            <dt>候选快照</dt>
            <dd>
              <code>{gate.result_revision}</code>
            </dd>
          </div>
        </dl>
      </details>
    </div>
  )
}
