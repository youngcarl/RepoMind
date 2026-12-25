import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  Braces,
  FileCode2,
  Files,
  GitCommitHorizontal,
  GitFork,
  Network,
  Search,
} from 'lucide-react'
import { useApi, type Repo, type Task } from './api'
import { Busy, DownloadButton, Problem, Status, stamp } from './ui'
import { Source } from './Code'
import { ImpactView } from './ImpactView'
import { LineagePanel, type SnapshotNav } from './Snapshots'
import { useState } from 'react'

export function TaskList({ tasks, openTask }: { tasks: Task[]; openTask: (id: string) => void }) {
  return (
    <>
      <header className="sub-heading">
        <h1>
          任务列表 <small>{tasks.length}</small>
        </h1>
      </header>
      <div className="panel task-list">
        {tasks.length ? (
          tasks.map((t) => (
            <button key={t.id} onClick={() => openTask(t.id)}>
              <Status status={t.status} />
              <span className="select-text">
                <strong>{t.prompt}</strong>
                <small>
                  {t.retry_of && '重试 · #' + t.retry_of.slice(0, 8) + ' · '}
                  {t.mode === 'external'
                    ? '外部补丁'
                    : t.mode === 'demo'
                      ? '示例回放'
                      : t.model || '远程 Agent'}{' '}
                  · {t.requested_by} · {stamp(t.created_at)}
                </small>
              </span>
              <ArrowUpRight size={16} />
            </button>
          ))
        ) : (
          <p className="empty">该仓库还没有任务。开发者可在左侧新建任务。</p>
        )}
      </div>
    </>
  )
}

type BrowserProps = {
  repo: Repo
  path: string
  start: number
  end: number
  impact: boolean
  openPath: (path: string, impact?: boolean) => void
  search: () => void
  showLineage: boolean
  toggleLineage: () => void
  snapshots: SnapshotNav
}
export function RepoBrowser({
  repo,
  path,
  start,
  end,
  impact,
  openPath,
  search,
  showLineage,
  toggleLineage,
  snapshots,
}: BrowserProps) {
  const api = useApi()
  const [filter, setFilter] = useState('')
  const file = repo.files.find((f) => f.path === path)
  const source = useQuery({
    queryKey: ['source', repo.id, path],
    queryFn: ({ signal }) => api.source(repo.id, path, signal),
    enabled: !!file && !impact,
  })
  const dependencies = repo.edges.filter((edge) => edge.source === path || edge.target === path)
  const files = repo.files.filter((f) => f.path.toLowerCase().includes(filter.toLowerCase()))
  return (
    <>
      <header className="sub-heading">
        <h1>{repo.name}</h1>
        <div className="toolbar">
          <button className="btn lineage-toggle" aria-expanded={showLineage} onClick={toggleLineage}>
            <GitFork size={15} />
            快照关系
          </button>
          <button className="btn" onClick={search}>
            <Search size={15} />
            搜索代码
          </button>
          <DownloadButton kind="archive" id={repo.id} />
        </div>
      </header>
      <div className="meta">
        <span>
          <GitCommitHorizontal size={16} />
          <code title={repo.revision}>{repo.revision.slice(0, 8)}</code>
        </span>
        <span>
          <Files size={15} />
          {repo.files.length} 个文件
        </span>
        <span>
          <Braces size={15} />
          {repo.symbols} 个符号
        </span>
        <span>
          <Network size={15} />
          {repo.edges.length} 条依赖
        </span>
      </div>
      {showLineage && <LineagePanel repo={repo} nav={snapshots} />}
      <div className="explorer">
        <div className="panel file-list">
          <input
            type="search"
            placeholder="筛选文件…"
            aria-label="筛选文件"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          {files.length ? (
            files.map((f) => (
              <button
                key={f.path}
                aria-current={f.path === path ? 'page' : undefined}
                title={f.path}
                onClick={() => openPath(f.path, impact)}
              >
                <FileCode2 size={15} />
                <span>{f.path}</span>
              </button>
            ))
          ) : (
            <p className="empty">没有匹配文件</p>
          )}
        </div>
        <article>
          {!file ? (
            <p className="empty">请选择仓库中存在的文件。</p>
          ) : (
            <>
              <nav className="tabs file-tabs" aria-label="文件视图">
                <button aria-current={!impact ? 'page' : undefined} onClick={() => openPath(path)}>
                  <FileCode2 size={16} />
                  源码
                </button>
                <button aria-current={impact ? 'page' : undefined} onClick={() => openPath(path, true)}>
                  <Network size={16} />
                  影响分析
                </button>
              </nav>
              {impact ? (
                <ImpactView repo={repo} target={{ kind: 'file', path }} openPath={openPath} />
              ) : (
                <>
                  <div className="panel source">
                    <header>
                      <h3>{path}</h3>
                      <small>
                        {file.language} · {file.lines} 行
                      </small>
                    </header>
                    {source.isPending ? (
                      <Busy />
                    ) : source.error ? (
                      <Problem error={source.error} retry={() => source.refetch()} />
                    ) : (
                      <Source key={file.path} content={source.data.content} start={start} end={end} />
                    )}
                  </div>
                  {!!dependencies.length && (
                    <section className="panel dependencies">
                      <h3>
                        <Network size={16} />
                        文件依赖
                      </h3>
                      {dependencies.map((edge, i) => (
                        <div key={i}>
                          <button
                            className="link"
                            disabled={edge.source === path}
                            onClick={() => openPath(edge.source)}
                          >
                            {edge.source}
                          </button>
                          <ArrowRight size={14} />
                          <button
                            className="link"
                            disabled={edge.target === path}
                            onClick={() => openPath(edge.target)}
                          >
                            {edge.target}
                          </button>
                        </div>
                      ))}
                    </section>
                  )}
                </>
              )}
            </>
          )}
        </article>
      </div>
    </>
  )
}
