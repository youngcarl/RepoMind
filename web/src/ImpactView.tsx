import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  ChevronRight,
  FileCode2,
  FileDiff,
  FlaskConical,
  GitFork,
  Info,
  Network,
} from 'lucide-react'
import { useApi, type Impact, type Repo } from './api'
import { Busy, Problem } from './ui'

type Selection = { kind: 'task'; id: string } | { kind: 'file'; path: string }
type Navigation = { repo: Repo; openPath: (path: string) => void }
type Scope = 'incoming' | 'outgoing' | 'tests'
type Importer = Impact['affected'][number]
type DiagramNode = { path: string; role: string; root?: boolean }
type Entry = { path: string; distance?: number; isTest: boolean }

export function ImpactView({ repo, target, openPath }: Navigation & { target: Selection }) {
  const api = useApi()
  const key = target.kind === 'task' ? target.id : target.path
  const query = useQuery({
    queryKey: ['impact', repo.id, target.kind, key],
    queryFn: ({ signal }) =>
      target.kind === 'task'
        ? api.taskImpact(target.id, signal)
        : api.fileImpact(repo.id, target.path, signal),
    staleTime: 60000,
  })
  if (query.isPending) return <Busy label="正在分析导入关系" />
  if (query.isError) return <Problem error={query.error} retry={() => query.refetch()} />
  if (!query.data.roots.length) return <p className="empty">未找到可分析的文件。</p>
  return (
    <ImpactResults
      key={target.kind + ':' + key}
      repo={repo}
      task={target.kind === 'task'}
      data={query.data}
      openPath={openPath}
    />
  )
}

export function ImpactResults({
  repo,
  openPath,
  data,
  task,
}: Navigation & { data: Impact; task: boolean }) {
  // For multiple changed files the server assigns one shortest chain per importer.
  // Do not attribute the same path to every root, or count changed files as importers.
  const [selected, setSelected] = useState(data.affected[0]?.chain.at(-1) ?? data.roots[0])
  const root = data.roots.includes(selected) ? selected : data.roots[0]
  const direct = data.affected.filter((item) => item.distance === 1).length
  const sources = useMemo(() => new Set(repo.files.map((f) => f.path)), [repo.files])
  const tests = useMemo(() => new Set(data.tests), [data.tests])
  const importers = data.affected.filter((item) => item.chain.at(-1) === root)
  const dependencies = data.dependencies
    .filter((edge) => edge.source === root)
    .map((edge) => edge.target)
  const unsupported = data.unsupported.includes(root)
  const openSource = (path: string) => {
    if (sources.has(path)) openPath(path)
  }
  return (
    <section aria-label="影响分析结果" className="panel impact-view">
      <header>
        <h3>
          <Network size={17} />
          影响范围
        </h3>
        <dl aria-label="全部文件统计">
          <div>
            <dt>直接引用</dt>
            <dd>{direct}</dd>
          </div>
          <div>
            <dt>间接引用</dt>
            <dd>{data.affected.length - direct}</dd>
          </div>
          <div>
            <dt>相关测试</dt>
            <dd>{data.tests.length}</dd>
          </div>
        </dl>
      </header>
      {task && (
        <div className="roots" role="group" aria-label="变更文件">
          {data.roots.length <= 3 ? (
            data.roots.map((path) => (
              <button
                key={path}
                aria-label={'选择变更文件 ' + path}
                aria-pressed={root === path}
                title={path}
                onClick={() => setSelected(path)}
              >
                {tests.has(path) ? <FlaskConical size={14} /> : <FileDiff size={14} />}
                <code className="ellipsis">{path}</code>
              </button>
            ))
          ) : (
            <label>
              变更文件（{data.roots.length}）
              <select
                value={root}
                aria-label="选择变更文件"
                onChange={(event) => setSelected(event.target.value)}
              >
                {data.roots.map((path) => (
                  <option key={path} value={path}>
                    {path}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}
      {unsupported ? (
        <p className="warning">未解析该文件的导入关系，仍需人工核对影响范围。</p>
      ) : (
        data.unsupported.length > 0 && (
          <p className="warning">
            另有 {data.unsupported.length} 个变更文件未解析导入关系，请逐一核对。
          </p>
        )
      )}
      <Focus
        key={root}
        root={root}
        task={task}
        importers={importers}
        dependencies={dependencies}
        sources={sources}
        tests={tests}
        openSource={openSource}
      />
      <footer>
        <Info size={15} />
        <p>
          仅分析基线快照中的静态导入，可能遗漏动态调用。
          {data.roots.length > 1 && '变更文件不计入引用方；每个引用方只展示一条最短路径。'}
          相关测试是复核建议，不代表测试通过。
        </p>
      </footer>
    </section>
  )
}

type FocusProps = {
  root: string
  task: boolean
  importers: Importer[]
  dependencies: string[]
  sources: Set<string>
  tests: Set<string>
  openSource: (path: string) => void
}
function Focus({ root, task, importers, dependencies, sources, tests, openSource }: FocusProps) {
  const [scope, setScope] = useState<Scope>(
    importers.length || !dependencies.length ? 'incoming' : 'outgoing',
  )
  const [inbound, setInbound] = useState(importers[0]?.path)
  const [outbound, setOutbound] = useState(dependencies[0])
  const selected = importers.find((item) => item.path === inbound) ?? importers[0]
  const dependency = dependencies.includes(outbound) ? outbound : dependencies[0]
  const rootNode = { path: root, role: task ? '变更文件' : '当前文件', root: true }
  const nodes: DiagramNode[] = []
  // Keep the selected path in true import order. A reciprocal dependency is a
  // separate outbound edge, never pretend it extends an incoming shortest path.
  if (
    selected &&
    (scope !== 'outgoing' || (selected.distance === 1 && !selected.chain.includes(dependency)))
  ) {
    selected.chain
      .slice(0, -1)
      .forEach((path, i) => nodes.push({ path, role: i ? '中间依赖' : '引用方' }))
  }
  nodes.push(rootNode)
  if (
    dependency &&
    (scope === 'outgoing' || (nodes.length < 3 && !nodes.some((node) => node.path === dependency)))
  )
    nodes.push({ path: dependency, role: '直接依赖' })
  const entries: Entry[] =
    scope === 'incoming'
      ? importers.map((item) => ({ path: item.path, distance: item.distance, isTest: item.is_test }))
      : (scope === 'outgoing' ? dependencies : Array.from(tests)).map((path) => ({
          path,
          isTest: tests.has(path),
        }))
  const tabs = { incoming: '受影响文件', outgoing: '直接依赖', tests: '相关测试' }
  const counts = { incoming: importers.length, outgoing: dependencies.length, tests: tests.size }
  return (
    <>
      <div className="impact-stage">
        <div className="impact-caption">
          <span>
            <GitFork size={15} />
            导入路径
          </span>
          <span>{nodes.length > 1 ? '箭头指向被导入的文件' : '未找到相关路径'}</span>
        </div>
        <ol aria-label="导入路径" className={'impact-chain' + (nodes.length > 3 ? ' vertical' : '')}>
          {nodes.map((node, index) => {
            const split = node.path.lastIndexOf('/') + 1
            const Icon = tests.has(node.path) ? FlaskConical : node.root && task ? FileDiff : FileCode2
            const available = sources.has(node.path)
            return (
              <li key={index} className={node.root ? 'root-node' : ''}>
                {index > 0 && <ArrowRight aria-hidden="true" size={24} className="edge" />}
                <button
                  onClick={() => openSource(node.path)}
                  disabled={!available}
                  aria-label={(available ? '打开源码 ' : '基线中不存在 ') + node.path}
                  title={available ? node.path : '基线中不存在 ' + node.path}
                >
                  <span>
                    <Icon size={14} />
                    {node.role}
                    {available && <ArrowUpRight size={13} />}
                  </span>
                  <code>{node.path.slice(split)}</code>
                  <small>{node.path.slice(0, split) || './'}</small>
                </button>
              </li>
            )
          })}
        </ol>
      </div>
      <nav aria-label="关系类型">
        {(Object.keys(tabs) as Scope[]).map((key) => (
          <button
            key={key}
            aria-label={tabs[key]}
            aria-pressed={key === scope}
            onClick={() => setScope(key)}
          >
            {tabs[key]}
            <span>{counts[key]}</span>
          </button>
        ))}
      </nav>
      <PathList
        key={scope}
        scope={scope}
        entries={entries}
        sources={sources}
        selected={scope === 'incoming' ? selected?.path : scope === 'outgoing' ? dependency : undefined}
        choose={scope === 'incoming' ? setInbound : scope === 'outgoing' ? setOutbound : openSource}
      />
    </>
  )
}

function PathList({
  scope,
  entries,
  selected,
  choose,
  sources,
}: {
  scope: Scope
  entries: Entry[]
  selected?: string
  choose: (path: string) => void
  sources: Set<string>
}) {
  const [filter, setFilter] = useState('')
  const filtered = entries.filter((item) =>
    item.path.toLowerCase().includes(filter.toLowerCase().trim()),
  )
  const empty = {
    incoming: '未发现指向当前文件的其他引用路径。',
    outgoing: '未发现当前文件直接导入的仓库文件。',
    tests: '未识别到相关测试文件，请手动核对覆盖范围。',
  }
  const action = { incoming: '查看引用路径 ', outgoing: '查看依赖路径 ', tests: '打开测试源码 ' }
  return (
    <div className="impact-list">
      {scope === 'tests' && (
        <p className="impact-explainer">本次分析涉及的测试文件，建议在应用补丁后运行。</p>
      )}
      {entries.length > 6 && (
        <input
          type="search"
          value={filter}
          aria-label="筛选路径"
          placeholder="筛选路径…"
          onChange={(e) => setFilter(e.target.value)}
        />
      )}
      <div className="impact-rows">
        {filtered.length ? (
          filtered.map((item) => (
            <button
              key={item.path}
              onClick={() => choose(item.path)}
              disabled={scope === 'tests' && !sources.has(item.path)}
              aria-label={action[scope] + item.path}
              aria-description={
                item.distance === 1
                  ? '直接引用'
                  : item.distance
                    ? '间接引用，' + item.distance + ' 级'
                    : undefined
              }
              aria-pressed={scope === 'tests' ? undefined : selected === item.path}
            >
              {item.isTest ? <FlaskConical size={15} /> : <FileCode2 size={15} />}
              <code>{item.path}</code>
              {item.distance !== undefined && (
                <small>{item.distance === 1 ? '直接' : '间接 · ' + item.distance + ' 级'}</small>
              )}
              {scope === 'tests' ? <ArrowUpRight size={15} /> : <ChevronRight size={15} />}
            </button>
          ))
        ) : (
          <p className="empty">{entries.length ? '没有匹配的路径。' : empty[scope]}</p>
        )}
      </div>
    </div>
  )
}
