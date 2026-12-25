import { useQuery } from '@tanstack/react-query'
import { TestChanges, validTestChanges } from './TestChanges'
import { CallReview, validCallImpact } from './CallReview'
import { useId } from 'react'
import { useApi, type ProposalDelta } from './api'
import { Busy, Problem } from './ui'
import { DependencyResults, validDelta } from './DependencyChanges'
import type { LaunchProps } from './ProposalDependencies'
import { patchDigest } from './diff'

// The server sorts Unicode code points, not locale collation or UTF-16 code units.
function comparePaths(a: string, b: string) {
  const left = Array.from(a),
    right = Array.from(b)
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const order = left[i].codePointAt(0)! - right[i].codePointAt(0)!
    if (order) return order
  }
  return left.length - right.length
}

function matchesBinding(
  data: Omit<ProposalDelta, 'added' | 'removed'>,
  { task, repo, patches }: Pick<LaunchProps, 'task' | 'repo' | 'patches'>,
  digest: string,
) {
  if (
    !data ||
    data.task_id !== task.id ||
    data.repo_id !== repo.id ||
    task.repo_id !== repo.id ||
    data.revision !== repo.revision ||
    data.candidate_revision === repo.revision ||
    data.patch_sha256 !== digest ||
    (task.review?.patch_sha256 && digest !== task.review.patch_sha256) ||
    (task.review?.base_revision && repo.revision !== task.review.base_revision) ||
    typeof data.candidate_revision !== 'string' ||
    !/^[a-f0-9]{64}$/.test(data.candidate_revision) ||
    !Array.isArray(data.changed) ||
    !patches.length ||
    data.changed.length !== patches.length
  )
    return false
  const base = new Set(repo.files.map((f) => f.path))
  const paths = patches.map((f) => f.path).sort(comparePaths)
  if (paths.some((path, i) => !path || path !== data.changed[i] || path === paths[i - 1])) return false
  // Task proposals are restricted to in-place edits: only the changed files
  // can have different outgoing imports. A removed edge cannot also be added.
  if (patches.some((file) => file.created || file.removed || !base.has(file.path))) return false
  return true
}
export function matchesProposal(
  data: ProposalDelta,
  props: Pick<LaunchProps, 'task' | 'repo' | 'patches'>,
  digest: string,
) {
  if (!matchesBinding(data, props, digest)) return false
  const base = new Set(props.repo.files.map((f) => f.path))
  const changed = new Set(data.changed)
  if (!validDelta(data.added, base) || !validDelta(data.removed, base)) return false
  const seen = new Set<string>()
  for (const delta of [data.added, data.removed]) {
    if (delta.cycles.some(({ loop }) => !changed.has(loop[0]))) return false
    for (const { source, target } of delta.edges) {
      const key = JSON.stringify([source, target])
      if (!changed.has(source) || seen.has(key)) return false
      seen.add(key)
    }
  }
  return true
}

export default function Report(props: LaunchProps & { openDiff: (path: string) => void }) {
  const instance = useId()
  const api = useApi()
  const { task, repo, patch, title } = props
  const query = useQuery({
    queryKey: ['proposal-report', title, task.id, repo.id, repo.revision, instance],
    queryFn: async ({ signal }) => {
      const digest = await patchDigest(task.diff)
      signal.throwIfAborted()
      if (title === '调用兼容性') {
        const data = await api.callImpact(task.id, signal)
        if (matchesBinding(data, props, digest) && validCallImpact(data, props.repo, props.patches))
          return { kind: 'calls' as const, data }
      } else if (title === '测试变更审查') {
        const data = await api.testChanges(task.id, signal)
        if (matchesBinding(data, props, digest) && validTestChanges(data, props.repo, props.patches))
          return { kind: 'tests' as const, data }
      } else {
        const data = await api.proposalDependencies(task.id, signal)
        if (matchesProposal(data, props, digest)) return { kind: 'imports' as const, data }
      }
      throw new Error(title + '与当前任务、补丁或基准快照不一致，请刷新后重试。')
    },
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  })
  if (query.isPending || query.isFetching) return <Busy label={'正在核对' + title} />
  if (query.error || (patch && patch !== query.data.data.patch_sha256))
    return (
      <Problem
        error={query.error ?? new Error(title + '与当前讨论的补丁摘要不一致，请刷新后重试。')}
        retry={() => query.refetch()}
      />
    )
  if (query.data.kind === 'calls')
    return <CallReview data={query.data.data} openSource={props.openSource} openDiff={props.openDiff} />
  if (query.data.kind === 'tests')
    return <TestChanges data={query.data.data} openSource={props.openSource} openDiff={props.openDiff} />
  return (
    <DependencyResults
      data={query.data.data}
      base={repo}
      openSource={(_, path) => props.openSource(path)}
      openDiff={props.openDiff}
    />
  )
}
