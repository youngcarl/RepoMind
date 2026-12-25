import { defaultPair } from './defaultPair'
import './compare.css'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import {
  ArrowLeftRight,
  ArrowUpRight,
  BookMarked,
  Check,
  ChevronDown,
  Download,
  FileDiff,
  FlaskConical,
  GitCompareArrows,
  Link2,
  Network,
  Plus,
} from 'lucide-react'
import { useApi, type Comparison, type Repo, type Session } from './api'
import { Busy, Problem } from './ui'
import { ImpactResults } from './ImpactView'
import { Changes } from './Changes'
import { CheckDependencies } from './DependencyChanges'

type Route = { base: string; head?: string; tab?: string; path?: string; filter?: string }
type Navigate = (route: Route) => void
export type OpenSource = (id: string, path: string) => void
type Props = {
  repos: Repo[]
  params: URLSearchParams
  session: Session
  upload: () => void
  rememberRepo: (next: Repo) => void
  navigate: Navigate
  openSource: OpenSource
}

export { defaultPair } from './defaultPair'
export function CompareView({
  repos,
  params,
  session,
  upload,
  rememberRepo,
  navigate,
  openSource,
}: Props) {
  const api = useApi()
  const fallback = defaultPair(repos)
  const baseId = params.get('base') || fallback.base
  const headId = params.get('head') || repos.find((r) => r.id !== baseId)?.id
  const base = repos.find((r) => r.id === baseId)
  const head = repos.find((r) => r.id === headId)
  const developer = session.role === 'developer'
  const example = useMutation({ mutationFn: (id: string) => api.exampleRepo(id) })
  const canLoad = developer && session.demo && repos.length === 1 && repos[0].sample
  const valid = !!base && !!head && base.id !== head.id
  const summary = useQuery({
    queryKey: ['compare', baseId, headId],
    queryFn: ({ signal }) => api.compare(base!.id, head!.id, signal),
    enabled: valid,
    staleTime: 60000,
  })
  function loadExample() {
    const sample = repos[0]
    if (!canLoad || example.isPending) return
    example.mutate(sample.id, {
      onSuccess: (next) => {
        rememberRepo(next)
        navigate({ base: sample.id, head: next.id })
      },
    })
  }
  return (
    <section className="comparison" aria-label="快照对比工作台">
      <header className="sub-heading">
        <h1>快照对比</h1>
        <div className="toolbar">
          {developer && (
            <button className="btn" disabled={example.isPending} onClick={upload}>
              <Plus size={15} />
              导入快照
            </button>
          )}
          {valid && summary.data && (
            <ReportButton key={base.id + ':' + head.id} base={base.id} head={head.id} />
          )}
        </div>
      </header>
      {repos.length < 2 ? (
        <section className="panel compare-empty">
          <span>
            <GitCompareArrows size={27} />
          </span>
          <h2>{repos.length ? '还需一份快照' : '从两份代码快照开始'}</h2>
          <p>
            {!developer
              ? '请等待开发者导入两个代码版本。'
              : canLoad
                ? '载入示例版本，查看同一仓库的文件变化、依赖影响和候选测试。'
                : '使用上方「导入快照」上传同一项目的不同版本，比较文件和依赖变化。'}
          </p>
          {canLoad && (
            <>
              <button className="btn primary" disabled={example.isPending} onClick={loadExample}>
                <FlaskConical size={16} />
                {example.isPending ? '正在载入…' : '载入示例对比'}
              </button>
              <small>仅创建示例快照，不启动任务或调用模型。</small>
            </>
          )}
          {example.error && <Problem error={example.error} />}
        </section>
      ) : !valid ? (
        <div className="warning" role="alert">
          链接中的快照不可用或相同。{' '}
          <button className="link" onClick={() => navigate(fallback)}>
            重新选择快照
          </button>
        </div>
      ) : (
        <>
          <PairPicker repos={repos} base={base} head={head} navigate={navigate} />
          {summary.isPending ? (
            <Busy label="正在比较快照" />
          ) : summary.error ? (
            <Problem error={summary.error} retry={() => summary.refetch()} />
          ) : (
            <Result
              key={base.id + ':' + head.id}
              base={base}
              head={head}
              data={summary.data}
              params={params}
              navigate={navigate}
              openSource={openSource}
            />
          )}
        </>
      )}
    </section>
  )
}

function ReportButton({ base, head }: { base: string; head: string }) {
  const api = useApi()
  const download = useMutation({ mutationFn: () => api.compareReport(base, head) })
  return (
    <div className="download">
      <button
        className="btn primary"
        title="ZIP 包内含 HTML、Markdown 与 JSON 报告"
        onClick={() => download.mutate()}
        disabled={download.isPending}
      >
        <Download size={15} />
        {download.isPending ? '正在下载…' : '下载对比报告'}
      </button>
      {download.error && <Problem error={download.error} />}
    </div>
  )
}

type Pair = { base: Repo; head: Repo }
function PairPicker({ repos, base, head, navigate }: Pair & { repos: Repo[]; navigate: Navigate }) {
  const swap = () => navigate({ base: head.id, head: base.id })
  function picker(repo: Repo, original: boolean) {
    const label = original ? '基准快照' : '目标快照'
    return (
      <label className="picker">
        <span>
          <BookMarked size={14} />
          {label}
        </span>
        <div>
          <select
            aria-label={label}
            title={repo.name + ' · ' + repo.revision}
            value={repo.id}
            onChange={({ target: { value } }) => {
              if (value === (original ? head.id : base.id)) swap()
              else navigate(original ? { base: value, head: head.id } : { base: base.id, head: value })
            }}
          >
            {repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name} · {r.revision.slice(0, 8)}
              </option>
            ))}
          </select>
          <ChevronDown size={16} />
        </div>
      </label>
    )
  }
  return (
    <div className="panel pair-picker">
      {picker(base, true)}
      <button className="swap" title="交换快照" aria-label="交换快照" onClick={swap}>
        <ArrowLeftRight size={17} />
      </button>
      {picker(head, false)}
    </div>
  )
}

const views = [
  ['changes', '变更文件', FileDiff],
  ['impact', '影响对比', Network],
  ['tests', '候选测试', FlaskConical],
] as const
type ResultProps = Pair & {
  data: Comparison
  params: URLSearchParams
  navigate: Navigate
  openSource: OpenSource
}

function Result({ base, head, data, params, navigate, openSource }: ResultProps) {
  const active = views.find(([key]) => key === params.get('tab'))?.[0] ?? 'changes'
  const pair = { base: base.id, head: head.id }
  const path = params.get('path')
  const filter = params.get('filter')
  return (
    <section className="compare-results" aria-label="快照对比结果">
      <div className="compare-nav">
        <nav className="tabs" aria-label="对比视图">
          {views.map(([key, label, Icon]) => (
            <button
              key={key}
              aria-label={label}
              aria-current={active === key ? 'page' : undefined}
              onClick={() =>
                navigate({ ...pair, tab: key, ...(path && { path }), ...(filter && { filter }) })
              }
            >
              <Icon size={16} />
              {label}
              {key !== 'impact' && (
                <span>{key === 'tests' ? data.tests.length : data.changes.length}</span>
              )}
            </button>
          ))}
        </nav>
        <CheckDependencies
          key={JSON.stringify([base.id, base.revision, head.id, head.revision])}
          base={base}
          head={head}
          openSource={openSource}
        />
        <CopyLink key={params.toString()} />
      </div>
      {active === 'impact' ? (
        <div className="comparison-impacts">
          <SnapshotImpact label="基准影响" repo={base} impact={data.before} openSource={openSource} />
          <SnapshotImpact label="目标影响" repo={head} impact={data.after} openSource={openSource} />
        </div>
      ) : active === 'tests' ? (
        <Candidates data={data} openSource={openSource} />
      ) : (
        <Changes
          data={data}
          path={path}
          filter={filter}
          openSource={openSource}
          pick={(choice) => navigate({ ...pair, tab: 'changes', ...choice })}
        />
      )}
    </section>
  )
}

function CopyLink() {
  const [status, setStatus] = useState<'idle' | 'copied' | 'manual'>('idle')
  const link = window.location.origin + window.location.pathname + window.location.hash
  return (
    <div className="copy-link">
      <button
        aria-label="复制对比链接"
        className="icon-btn"
        title={status === 'copied' ? '已复制' : '复制对比链接'}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(link)
            setStatus('copied')
          } catch {
            setStatus('manual')
          }
        }}
      >
        {status === 'copied' ? <Check className="pass" size={16} /> : <Link2 size={17} />}
      </button>
      {status === 'manual' && (
        <label>
          请手动复制链接
          <input
            autoFocus
            aria-label="对比链接"
            value={link}
            readOnly
            onFocus={(e) => e.target.select()}
            onBlur={() => setStatus('idle')}
          />
        </label>
      )}
    </div>
  )
}

function SnapshotImpact({
  label,
  repo,
  impact,
  openSource,
}: {
  label: string
  repo: Repo
  impact: Comparison['before']
  openSource: OpenSource
}) {
  return (
    <section aria-label={label}>
      <h3>
        {label}
        <code className="ellipsis" title={repo.name}>
          {repo.name} · {repo.revision.slice(0, 8)}
        </code>
      </h3>
      {impact && impact.roots.length ? (
        <ImpactResults task repo={repo} data={impact} openPath={(path) => openSource(repo.id, path)} />
      ) : (
        <p className="panel empty">此侧没有可分析的变更文件。</p>
      )}
    </section>
  )
}

function Candidates({ data, openSource }: { data: Comparison; openSource: OpenSource }) {
  const before = new Set(data.before?.tests)
  const after = new Set(data.after?.tests)
  return (
    <section className="candidates" aria-label="候选测试文件">
      <p className="hint">按文件路径对照两侧快照的相关测试。仅基于静态导入关系，不代表测试已执行。</p>
      {data.tests.length ? (
        <ul className="panel">
          {data.tests.map((path) => {
            const old = before.has(path),
              next = after.has(path)
            return (
              <li key={path}>
                <FlaskConical size={16} />
                <code>{path}</code>
                <small>{old && next ? '两侧共有' : old ? '仅基准' : next ? '仅目标' : '待确认'}</small>
                <div>
                  {old && (
                    <button
                      className="link"
                      aria-label={'基准源码 ' + path}
                      onClick={() => openSource(data.base.id, path)}
                    >
                      基准源码
                      <ArrowUpRight size={13} />
                    </button>
                  )}
                  {next && (
                    <button
                      className="link"
                      aria-label={'目标源码 ' + path}
                      onClick={() => openSource(data.head.id, path)}
                    >
                      目标源码
                      <ArrowUpRight size={13} />
                    </button>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      ) : (
        <p className="panel empty">没有识别出候选测试，请人工核查测试范围。</p>
      )}
    </section>
  )
}
