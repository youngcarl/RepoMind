import { useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  FilePenLine,
  FilePlus2,
  FileMinus2,
  FileSymlink,
  Search,
} from 'lucide-react'
import { useApi, type Change, type Comparison } from './api'
import { DiffFile } from './Code'
import { parseDiff } from './diff'
import { Busy, Problem } from './ui'
import type { OpenSource } from './CompareView'

const kinds = {
  modified: { label: '修改', Icon: FilePenLine },
  added: { label: '新增', Icon: FilePlus2 },
  deleted: { label: '删除', Icon: FileMinus2 },
  renamed: { label: '重命名', Icon: FileSymlink },
}
const kindKeys = Object.keys(kinds) as Change['kind'][]
type Choice = { path?: string; filter?: string }
type Props = {
  data: Comparison
  filter: string | null
  path: string | null
  pick: (choice: Choice) => void
  openSource: OpenSource
}

export function Changes({ data, filter, path, pick, openSource }: Props) {
  const [search, setSearch] = useState('')
  const preview = useRef<HTMLDivElement>(null)
  const selectedKind = kindKeys.find((kind) => kind === filter)
  const q = search.trim().toLowerCase()
  const group = data.changes.filter((change) => !selectedKind || change.kind === selectedKind)
  const matched = group.filter(
    (change) => change.path.toLowerCase().includes(q) || change.old_path?.toLowerCase().includes(q),
  )
  // Searching only filters the index. Never download a succession of unrelated files as the user types.
  const current = path
    ? group.find((change) => change.path === path)
    : (group.find((change) => change.kind === 'modified') ?? group[0])
  const selected = current && matched.includes(current) ? current : undefined
  function choose(change: Change) {
    pick({ path: change.path, ...(selectedKind && { filter: selectedKind }) })
    if (window.matchMedia?.('(max-width: 760px)').matches)
      preview.current?.scrollIntoView({ block: 'start' })
  }
  return (
    <>
      <div className="change-controls" role="group" aria-label="变更类型">
        <button aria-label="全部" aria-pressed={!selectedKind} onClick={() => pick({})}>
          全部 <span>{data.changes.length}</span>
        </button>
        {kindKeys.map((kind) => {
          const { Icon, label } = kinds[kind]
          return (
            <button
              key={kind}
              className={kind}
              aria-label={label}
              aria-pressed={selectedKind === kind}
              onClick={() => pick({ filter: kind })}
            >
              <Icon size={14} />
              {label}
              <span>{data.counts[kind]}</span>
            </button>
          )
        })}
        <small>未变更 {data.counts.unchanged}</small>
      </div>
      {!data.changes.length ? (
        <p className="panel empty">两份快照的文件内容和路径一致。</p>
      ) : (
        <div className="change-browser">
          <section className="panel change-list" aria-label="变更文件列表">
            <label>
              <Search size={14} />
              <input
                aria-label="筛选变更文件"
                type="search"
                placeholder="查找文件或原路径…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </label>
            <div>
              {matched.length ? (
                matched.map((change) => {
                  const { Icon, label } = kinds[change.kind]
                  return (
                    <button
                      key={change.path}
                      className={change.kind}
                      aria-label={'查看变更 ' + change.path}
                      aria-pressed={selected?.path === change.path}
                      title={
                        label + ' · ' + (change.old_path ? change.old_path + ' → ' : '') + change.path
                      }
                      onClick={() => choose(change)}
                    >
                      <Icon size={15} />
                      <span>
                        <code>{change.path}</code>
                        {change.old_path && <small>原 {change.old_path}</small>}
                      </span>
                    </button>
                  )
                })
              ) : (
                <p className="empty">没有匹配的文件</p>
              )}
            </div>
          </section>
          <div ref={preview} className="change-preview">
            {selected ? (
              <Preview
                key={selected.path}
                base={data.base.id}
                head={data.head.id}
                change={selected}
                openSource={openSource}
              />
            ) : (
              <p className="panel empty">
                {matched.length ? '请从列表选择要查看的文件。' : '请选择其他变更类型，或调整搜索词。'}
              </p>
            )}
          </div>
        </div>
      )}
    </>
  )
}

function Preview({
  base,
  head,
  change,
  openSource,
}: {
  base: string
  head: string
  change: Change
  openSource: OpenSource
}) {
  const api = useApi()
  const { kind, path, old_path, old_lines, new_lines } = change
  const diff = useQuery({
    queryKey: ['compare-diff', base, head, path],
    queryFn: ({ signal }) => api.compareDiff(base, head, path, signal),
    enabled: kind !== 'renamed',
    staleTime: 60000,
  })
  const files = useMemo(
    () => (diff.data?.diff && !diff.data.omitted ? parseDiff(diff.data.diff) : []),
    [diff.data],
  )
  return (
    <section aria-label="文件变更详情">
      <header>
        <span className={'change-type ' + kind}>{kinds[kind].label}</span>
        <span className="line-change">
          <code>{old_lines}</code> 行 <ArrowRight size={13} />
          <code>{new_lines}</code> 行
        </span>
        <div>
          {kind !== 'added' && (
            <button className="link" onClick={() => openSource(base, old_path || path)}>
              基准源码
              <ArrowUpRight size={13} />
            </button>
          )}
          {kind !== 'deleted' && (
            <button className="link" onClick={() => openSource(head, path)}>
              目标源码
              <ArrowUpRight size={13} />
            </button>
          )}
        </div>
      </header>
      {kind === 'renamed' ? (
        <section className="panel rename">
          <h3>
            <FileSymlink size={16} />
            文件重命名
          </h3>
          <div>
            <code>{old_path}</code>
            <ArrowRight size={16} />
            <code>{path}</code>
          </div>
          <p className="hint">文件内容未变更，可分别查看两侧源码。</p>
        </section>
      ) : diff.isPending ? (
        <Busy label="正在加载文件差异" />
      ) : diff.error ? (
        <Problem error={diff.error} retry={() => diff.refetch()} />
      ) : diff.data.omitted ? (
        <p className="warning">{diff.data.reason || '差异过大，未提供行级预览。'}</p>
      ) : files.length &&
        files.every((file) => !file.rows.length) &&
        old_lines === 0 &&
        new_lines === 0 ? (
        <p className="panel empty">
          {kind === 'added' ? '新增空文件' : kind === 'deleted' ? '删除空文件' : '空文件'} · {path}
        </p>
      ) : files.length ? (
        files.map((file, i) => <DiffFile file={file} key={i} />)
      ) : diff.data.diff ? (
        <pre className="panel fallback">{diff.data.diff}</pre>
      ) : (
        <p className="panel empty">{diff.data.reason || '没有可预览的行级差异。'}</p>
      )}
    </section>
  )
}
