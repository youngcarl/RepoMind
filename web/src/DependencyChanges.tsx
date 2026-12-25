import { useQuery } from '@tanstack/react-query'
import {
  ArrowDown,
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  CircleMinus,
  CirclePlus,
  FileCode2,
  FileDiff,
  GitFork,
  Repeat2,
  Route,
} from 'lucide-react'
import { useState } from 'react'
import {
  useApi,
  type DependencyChanges,
  type DependencyDelta,
  type ProposalDelta,
  type Repo,
} from './api'
import type { OpenSource } from './CompareView'
import { Busy, Dialog, Problem } from './ui'
import './dependencies.css'

type Props = { base: Repo; head: Repo; openSource: OpenSource }

const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const maxPairs = (size: number) => (size * (size - 1)) / 2

export function validDelta(delta: DependencyDelta, paths: ReadonlySet<string>) {
  if (
    !delta ||
    ![delta.edge_count, delta.pair_count, delta.group_count].every(count) ||
    delta.edge_count > 32 * paths.size ||
    delta.pair_count > maxPairs(paths.size) ||
    delta.group_count * 2 > paths.size ||
    delta.group_count > delta.edge_count ||
    !Array.isArray(delta.edges) ||
    delta.edges.length !== Math.min(40, delta.edge_count) ||
    !Array.isArray(delta.cycles) ||
    delta.cycles.length !== Math.min(8, delta.group_count)
  )
    return false
  const edges = new Set<string>()
  for (const edge of delta.edges) {
    if (!edge || edge.source === edge.target || !paths.has(edge.source) || !paths.has(edge.target))
      return false
    edges.add(JSON.stringify([edge.source, edge.target]))
  }
  if (edges.size !== delta.edges.length) return false
  const nodes = new Set<string>()
  let files = 0
  let pairs = 0
  for (const cycle of delta.cycles) {
    if (
      !cycle ||
      !count(cycle.size) ||
      !count(cycle.pairs) ||
      !cycle.pairs ||
      cycle.pairs > maxPairs(cycle.size) ||
      !Array.isArray(cycle.loop) ||
      cycle.loop.length < 3 ||
      cycle.loop.length > cycle.size + 1 ||
      cycle.loop[0] !== cycle.loop.at(-1)
    )
      return false
    // The first hop witnesses this change, unless the edge list is only a prefix.
    if (delta.edge_count === delta.edges.length && !edges.has(JSON.stringify(cycle.loop.slice(0, 2))))
      return false
    for (const path of cycle.loop.slice(1)) {
      if (!paths.has(path) || nodes.has(path)) return false
      nodes.add(path)
    }
    pairs += cycle.pairs
    files += cycle.size
  }
  // Groups beyond the display limit still contribute to the totals.
  const hidden = delta.group_count - delta.cycles.length
  return (
    files + hidden * 2 <= paths.size &&
    (hidden ? pairs + hidden <= delta.pair_count : pairs === delta.pair_count)
  )
}

export function verifyDependencies(data: DependencyChanges, base: Repo, head: Repo) {
  const same = (ref: DependencyChanges['base'], repo: Repo) =>
    ref && ref.id === repo.id && ref.revision === repo.revision && ref.name === repo.name
  if (
    !data ||
    !same(data.base, base) ||
    !same(data.head, head) ||
    !count(data.renamed) ||
    data.renamed > Math.min(base.files.length, head.files.length) ||
    !validDelta(data.added, new Set(head.files.map((f) => f.path))) ||
    !validDelta(data.removed, new Set(base.files.map((f) => f.path)))
  )
    throw new Error('依赖变化记录与所选快照不一致，请重新检查。')
  return data
}

export function CheckDependencies(props: Props) {
  const [visible, setVisible] = useState(false)
  return (
    <>
      <button
        className="btn dependencies-trigger"
        aria-haspopup="dialog"
        onClick={() => setVisible(true)}
      >
        <GitFork size={15} />
        检查依赖变化
      </button>
      {visible && (
        <Dialog title="依赖变化" large close={() => setVisible(false)}>
          <DependencyReport {...props} />
        </Dialog>
      )}
    </>
  )
}

function DependencyReport({ base, head, openSource }: Props) {
  const api = useApi()
  const { data, error, refetch } = useQuery({
    queryKey: ['dependency-changes', base.id, base.revision, head.id, head.revision],
    queryFn: async ({ signal }) =>
      verifyDependencies(await api.compareDependencies(base.id, head.id, signal), base, head),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  })
  if (error) return <Problem error={error} retry={() => refetch()} />
  if (!data) return <Busy label="正在检查依赖变化" />
  return <DependencyResults data={data} base={base} head={head} openSource={openSource} />
}

type Candidate = { data: ProposalDelta; openDiff: (path: string) => void }
type ReportProps = { base: Repo; openSource: OpenSource } & (
  { data: DependencyChanges; head: Repo; openDiff?: never } | (Candidate & { head?: never })
)
export function DependencyResults(props: ReportProps) {
  const { base, head, data, openSource } = props
  const unchanged =
    !data.added.edge_count &&
    !data.removed.edge_count &&
    !data.added.pair_count &&
    !data.removed.pair_count
  return (
    <div className="dep-report">
      <section aria-label="依赖变化摘要" className="dep-summary">
        <div>
          <Route size={16} />
          {props.head ? (
            <strong>已对齐 {props.data.renamed} 个纯改名文件</strong>
          ) : (
            <strong>提案内存重放 · {props.data.changed.length} 个文件变更</strong>
          )}
          <span>静态分析 · 每个文件最多 32 条导入</span>
        </div>
        {!props.head && (
          <>
            <p>
              候选版本只在内存中计算，不会写入仓库，不代表评审通过。带变更标记的路径可定位提案差异，其余路径打开基准源码。
            </p>
            <dl className="dep-digests">
              <div>
                <dt>候选版本</dt>
                <dd>
                  <code>{props.data.candidate_revision}</code>
                </dd>
              </div>
              <div>
                <dt>基准版本</dt>
                <dd>
                  <code>{props.data.revision}</code>
                </dd>
              </div>
              <div>
                <dt>补丁 SHA-256</dt>
                <dd>
                  <code>{props.data.patch_sha256}</code>
                </dd>
              </div>
            </dl>
          </>
        )}
        <p>
          箭头从导入方指向被导入文件。循环按互相可达的文件对变化统计，每对只计一次；每个发生变化的强连通组展示一条闭合路径，首条连线为变化的导入边。静态结果不代表运行时行为。
        </p>
      </section>
      {unchanged && (
        <p className="dep-clear">
          <CheckCircle2 size={16} />
          未发现静态导入或循环关系变化。
        </p>
      )}
      <div className="dep-sides">
        <Side
          added
          delta={data.added}
          repo={head ?? base}
          openSource={openSource}
          candidate={!props.head ? props : undefined}
        />
        <Side added={false} delta={data.removed} repo={base} openSource={openSource} />
      </div>
    </div>
  )
}

function Side({
  added,
  delta,
  repo,
  openSource,
  candidate,
}: {
  candidate?: Candidate
  added: boolean
  delta: DependencyDelta
  repo: Repo
  openSource: OpenSource
}) {
  const side = added ? '目标' : '基准'
  const verb = added ? '新增' : '移除'
  const cycle = added ? '新增' : '解除'
  const Icon = added ? CirclePlus : CircleMinus
  const file = (path: string) => {
    const changed = candidate?.data.changed.includes(path)
    const label = changed ? '查看提案变更' : (candidate ? '基准' : side) + '源码'
    return (
      <button
        aria-label={label + ' ' + path}
        title={label + ' · ' + path}
        onClick={() => (changed && candidate ? candidate.openDiff(path) : openSource(repo.id, path))}
      >
        <code>{path}</code>
        {changed ? (
          <span className="dep-modified">
            <FileDiff size={12} />
            变更
          </span>
        ) : (
          <ArrowUpRight size={13} />
        )}
      </button>
    )
  }
  return (
    <section className={'dep-side ' + (added ? 'dep-add' : 'dep-remove')} aria-label={verb + '依赖'}>
      <header>
        <h3>
          <Icon size={16} />
          {verb}依赖
        </h3>
        <small>
          {candidate ? '候选版本' : side + '快照'} · {repo.name}{' '}
          <code>{(candidate?.data.candidate_revision ?? repo.revision).slice(0, 8)}</code>
        </small>
      </header>
      <dl>
        <div>
          <dt>导入边</dt>
          <dd>{delta.edge_count}</dd>
        </div>
        <div>
          <dt>互达文件对</dt>
          <dd>{delta.pair_count}</dd>
        </div>
        <div>
          <dt>强连通组</dt>
          <dd>{delta.group_count}</dd>
        </div>
      </dl>
      <section aria-label={cycle + '循环'}>
        <h3>
          <Repeat2 size={16} />
          {cycle}循环
        </h3>
        {delta.group_count > delta.cycles.length && <p>仅展示前 8 组，共 {delta.group_count} 组。</p>}
        {!delta.group_count && <p>没有{cycle}的互达文件对。</p>}
        {delta.cycles.map(({ loop, size, pairs }, index) => (
          <div className="dep-loop" key={loop[0]}>
            <div>
              <strong>组 {index + 1}</strong> · {size} 个文件
              <span>
                {pairs} 对{cycle}互达
              </span>
            </div>
            <ol aria-label={'循环路径 ' + (index + 1)}>
              {loop.map((path, i) => (
                <li key={i}>
                  {i === 0 ? (
                    <FileCode2 size={15} />
                  ) : i === loop.length - 1 ? (
                    <Repeat2 size={16} />
                  ) : (
                    <ArrowDown size={15} />
                  )}
                  {file(path)}
                </li>
              ))}
            </ol>
          </div>
        ))}
      </section>
      <section aria-label={verb + '导入'}>
        <h3>
          <GitFork size={15} />
          {verb}导入
        </h3>
        {delta.edge_count > delta.edges.length && <p>仅展示前 40 条，共 {delta.edge_count} 条。</p>}
        {!delta.edge_count ? (
          <p>没有{verb}的导入边。</p>
        ) : (
          <ul>
            {delta.edges.map(({ source, target }, i) => (
              <li key={i}>
                {file(source)}
                <ArrowRight aria-label="导入" size={16} />
                {file(target)}
              </li>
            ))}
          </ul>
        )}
      </section>
    </section>
  )
}
