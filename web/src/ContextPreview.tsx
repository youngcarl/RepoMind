import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRight,
  ChevronDown,
  FileCode2,
  Folder,
  Pin,
  PinOff,
  ShieldCheck,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { useApi, type ContextPreview, type Repo, type Task, type PinnedWindow } from './api'
import { Busy, Dialog, Problem, refLabel } from './ui'

type PreviewState = { data?: ContextPreview; error?: Error; pending?: boolean }

// The server counts Unicode code points, not JavaScript UTF-16 code units.
const codePoints = (text: string) => Array.from(text).length
// Keep this separator in sync with repomind.grounded.GAP. It counts toward
// the budget but is not source and must never appear inside a displayed excerpt.
const gap = '\n# ... [RepoMind: omitted source lines; do not match across this gap] ...\n'
const pair = (value: unknown): value is [number, number] =>
  Array.isArray(value) && value.length === 2 && value.every(Number.isSafeInteger)

function validParts(item: PinnedWindow, fileLines?: number) {
  const { parts, line_ranges: ranges, text } = item
  if (parts === undefined && ranges === undefined) return true
  if (
    !item.truncated ||
    !Array.isArray(parts) ||
    !Array.isArray(ranges) ||
    parts.length < 2 ||
    parts.length > 3 ||
    ranges.length !== parts.length ||
    (fileLines !== undefined && item.end > fileLines)
  )
    return false
  const pieces = text.split(gap)
  if (pieces.length !== parts.length) return false
  let previousEnd = 0
  let previousLine = 0
  for (const [i, piece] of pieces.entries()) {
    if (!pair(parts[i]) || !pair(ranges[i])) return false
    const [start, end] = parts[i]
    const [first, last] = ranges[i]
    // Every omitted source line occupies at least one code point (its LF).
    const omitted = first - previousLine - 1
    const terminated = piece.endsWith('\n')
    if (
      !piece ||
      end - start !== codePoints(piece) ||
      omitted < (i ? 1 : 0) ||
      start - previousEnd < omitted ||
      (first === 1 && start !== 0) ||
      (i === 0 && first !== item.start) ||
      last < first ||
      (!terminated && (i < parts.length - 1 || (fileLines !== undefined && last < fileLines))) ||
      piece.split('\n').length - Number(terminated) !== last - first + 1
    )
      return false
    previousEnd = end
    previousLine = last
  }
  return previousLine === item.end
}

function validWindows(
  { pinned_windows: windows, limits }: ContextPreview,
  pins: string[],
  files?: Repo['files'],
) {
  if (!pins.length) return windows === undefined
  if (
    !Array.isArray(windows) ||
    windows.length !== pins.length ||
    !limits ||
    ![limits.files, limits.per_file, limits.characters].every((n) => Number.isSafeInteger(n) && n > 0) ||
    limits.files > 6 ||
    limits.per_file > 11000 ||
    limits.characters > 26000
  )
    return false
  const remaining = new Set(pins)
  let total = 0
  for (const item of windows) {
    if (
      !item ||
      typeof item.path !== 'string' ||
      !item.path ||
      !remaining.delete(item.path) ||
      !Number.isSafeInteger(item.start) ||
      item.start < 1 ||
      !Number.isSafeInteger(item.end) ||
      item.end < item.start ||
      typeof item.truncated !== 'boolean' ||
      (!item.truncated && item.start !== 1) ||
      typeof item.text !== 'string' ||
      !item.text.trim() ||
      item.text.length > 2 * limits.per_file
    )
      return false
    const length = codePoints(item.text)
    total += length
    if (length > limits.per_file || total > limits.characters) return false
    if (!validParts(item, files?.find((file) => file.path === item.path)?.lines)) return false
  }
  return remaining.size === 0
}
// Compare scope independently of backend path sort order. No path-based rule
// should accidentally permit a sibling or suppress a requested exclusion.
function validPins(data: ContextPreview, requested: string[], files?: Repo['files']) {
  const pins = data.pinned_paths === undefined ? [] : data.pinned_paths
  return (
    Array.isArray(pins) &&
    pins.length <= 2 &&
    pins.length === requested.length &&
    new Set(pins).size === pins.length &&
    validWindows(data, pins, files) &&
    pins.length <= data.limits.files &&
    Array.isArray(data.inventory) &&
    Array.isArray(data.evidence) &&
    Array.isArray(data.excluded_paths) &&
    requested.every(
      (path) =>
        pins.includes(path) &&
        !data.excluded_paths.includes(path) &&
        data.inventory.includes(path) &&
        data.evidence.some((item) => item?.path === path),
    )
  )
}
export function validatePreview(data: ContextPreview, repo: Repo, excluded: string[], pinned: string[]) {
  const requested = new Set(excluded)
  const allowed = new Set(
    repo.files.filter((file) => !requested.has(file.path)).map((file) => file.path),
  )
  const returned = new Set(data.excluded_paths)
  const mismatch =
    returned.size !== requested.size ||
    returned.size !== data.excluded_paths.length ||
    excluded.some((path) => !returned.has(path))
  const paths = [
    ...data.inventory,
    ...data.candidate_tests,
    ...data.import_edges.flat(),
    ...data.evidence.map((ref) => ref.path),
  ]
  if (
    !data.digest?.trim() ||
    !data.model?.trim() ||
    !data.provider?.trim() ||
    data.file_count !== repo.files.length ||
    data.revision !== repo.revision ||
    mismatch ||
    !validPins(data, pinned, repo.files) ||
    data.limits.files > 6 ||
    data.limits.characters > 26000 ||
    data.limits.per_file > 11000 ||
    data.inventory.length > 100 ||
    data.evidence.length > 8 ||
    new Set(data.inventory).size !== data.inventory.length ||
    paths.some((path) => !allowed.has(path)) ||
    ![data.limits.files, data.limits.characters, data.limits.per_file].every(
      (value) => Number.isSafeInteger(value) && value > 0,
    )
  ) {
    throw new Error('预览与所选快照、排除范围、固定文件或外发限制不一致，请刷新后重新核对。')
  }
}

export function usePreview(repo: Repo, previousDigest?: string | null) {
  const api = useApi()
  const active = useRef<AbortController | null>(null)
  const [state, setState] = useState<PreviewState>({})
  useEffect(
    () => () => {
      active.current?.abort()
      active.current = null
    },
    [],
  )
  function reset() {
    active.current?.abort()
    active.current = null
    setState({})
  }
  async function request(prompt: string, excluded: string[], pinned: string[]) {
    active.current?.abort()
    const control = new AbortController()
    active.current = control
    setState({ pending: true })
    try {
      const data = await api.preview(
        {
          repo_id: repo.id,
          prompt,
          excluded_paths: excluded,
          ...(pinned.length && { pinned_paths: pinned }),
        },
        control.signal,
      )
      // Some transports can still resolve after abort. Only this exact request
      // may enable a consent prompt, even after an edit and an immediate undo.
      if (active.current !== control) return
      validatePreview(data, repo, excluded, pinned)
      if (previousDigest && data.digest === previousDigest)
        throw new Error('预览仍指向原任务，未载入旧授权。请重新预览核对。')
      setState({ data })
    } catch (error) {
      if (active.current === control)
        setState({ error: error instanceof Error ? error : new Error('外发预览失败') })
    } finally {
      if (active.current === control) active.current = null
    }
  }
  return { ...state, request, reset }
}

type ScopeItem = { path: string; files: string[]; directory: boolean }
function scopeItems(files: Repo['files']): ScopeItem[] {
  const directories = new Map<string, string[]>()
  const entries: ScopeItem[] = []
  for (const { path } of files) {
    for (let slash = path.indexOf('/'); slash !== -1; slash = path.indexOf('/', slash + 1)) {
      const folder = path.slice(0, slash + 1)
      if (!directories.has(folder)) directories.set(folder, [])
      directories.get(folder)!.push(path)
    }
    entries.push({ path, directory: false, files: [path] })
  }
  for (const [path, files] of directories) entries.push({ path, directory: true, files })
  return entries.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0))
}

type ScopeProps = {
  repo: Repo
  excluded: string[]
  pinned: string[]
  change: (value: string[], pins: string[]) => void
  disabled: boolean
}
export function ScopeEditor({ repo, excluded, pinned, change, disabled }: ScopeProps) {
  const [open, setOpen] = useState(false)
  const [notice, setNotice] = useState('')
  const [search, setSearch] = useState('')
  const entries = useMemo(() => scopeItems(repo.files), [repo.files])
  const filtered = entries.filter((item) =>
    item.path.toLowerCase().includes(search.trim().toLowerCase()),
  )
  const omitted = new Set(excluded)
  function toggle(paths: string[], checked: boolean) {
    const next = new Set(omitted)
    for (const path of paths) {
      if (checked) next.add(path)
      else next.delete(path)
    }
    const removed = pinned.filter((path) => next.has(path))
    setNotice(removed.length ? '已取消固定被排除的文件：' + removed.join('、') : '')
    change(
      [...next].sort(),
      pinned.filter((path) => !next.has(path)),
    )
  }
  function updatePins(next: string[]) {
    setNotice('')
    change(excluded, next.sort())
  }
  function togglePin(path: string) {
    if (disabled || omitted.has(path)) return
    if (pinned.includes(path)) updatePins(pinned.filter((p) => p !== path))
    else if (pinned.length < 2) updatePins([...pinned, path])
  }
  return (
    <div className="scope-editor">
      <button
        className="scope-toggle"
        type="button"
        aria-label="调整外发范围"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <SlidersHorizontal size={15} />
        调整外发范围
        <small>
          已排除 {excluded.length} / {repo.files.length}
          {pinned.length > 0 ? ' · 固定 ' + pinned.length : ''}
        </small>
        <ChevronDown size={15} />
      </button>
      {pinned.length > 0 && (
        <div className="scope-picked" role="group" aria-label="当前固定文件">
          {pinned.map((path) => (
            <button
              type="button"
              key={path}
              disabled={disabled}
              onClick={() => togglePin(path)}
              aria-label={'取消固定 ' + path}
            >
              <Pin size={13} />
              <code>{path}</code>
              <X size={13} />
            </button>
          ))}
          <button type="button" className="link" disabled={disabled} onClick={() => updatePins([])}>
            清空固定
          </button>
        </div>
      )}
      {notice && (
        <p className="pin-notice" role="status">
          {notice}
        </p>
      )}
      {open && (
        <div className="scope-picker">
          <p className="hint">勾选即排除。目录按当前快照展开为所有子文件，包括筛选后不可见的文件。</p>
          <p className="hint scope-pin-note">
            最多固定 2
            个文件。固定文件优先用于规划，并在编辑和修正时保留上下文，不要求修改。其他文件仍可入选。
          </p>
          <div className="scope-search">
            <input
              aria-label="筛选文件与目录"
              type="search"
              placeholder="筛选文件与目录…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') e.preventDefault()
              }}
            />
            <button
              type="button"
              className="link"
              disabled={disabled || excluded.length === 0}
              onClick={() => {
                setNotice('')
                change([], pinned)
              }}
            >
              清空排除
            </button>
          </div>
          <div className="scope-list" role="group" aria-label="排除路径">
            {filtered.length ? (
              filtered.map((item) => {
                const count = item.files.filter((path) => omitted.has(path)).length
                const Icon = item.directory ? Folder : FileCode2
                const selected = pinned.includes(item.path)
                const unavailable = omitted.has(item.path) || (!selected && pinned.length >= 2)
                return (
                  <div className={'scope-row' + (selected ? ' is-pinned' : '')} key={item.path}>
                    <label className={item.directory ? 'scope-dir' : ''}>
                      <input
                        type="checkbox"
                        aria-label={(item.directory ? '排除目录 ' : '排除文件 ') + item.path}
                        ref={(node) => {
                          if (node) node.indeterminate = count > 0 && count < item.files.length
                        }}
                        checked={count === item.files.length}
                        disabled={disabled}
                        onChange={(e) => toggle(item.files, e.target.checked)}
                      />
                      <Icon size={14} />
                      <code>{item.path}</code>
                      {item.directory && (
                        <small>
                          {count} / {item.files.length}
                        </small>
                      )}
                    </label>
                    {!item.directory && (
                      <button
                        className="scope-pin"
                        type="button"
                        aria-label={'固定文件 ' + item.path}
                        aria-pressed={selected}
                        title={
                          selected
                            ? '取消固定'
                            : count
                              ? '已排除的文件不能固定'
                              : unavailable
                                ? '最多固定 2 个文件'
                                : '优先用于规划、编辑和修正'
                        }
                        disabled={disabled || unavailable}
                        onClick={() => togglePin(item.path)}
                      >
                        {selected ? <PinOff size={14} /> : <Pin size={14} />}
                        {selected ? '已固定' : '固定'}
                      </button>
                    )}
                  </div>
                )
              })
            ) : (
              <p className="hint">没有匹配的文件或目录。</p>
            )}
          </div>
        </div>
      )}
      {excluded.length === repo.files.length && (
        <p role="alert" className="warning">
          请至少保留一个文件用于检索和编辑。
        </p>
      )}
    </div>
  )
}

const sections = {
  evidence: '规划片段',
  inventory: '候选路径',
  candidate_tests: '候选测试',
  import_edges: '导入关系',
  excluded_paths: '已排除',
} as const
type Section = keyof typeof sections
function Entries({ data, view }: { data: ContextPreview; view: Section }) {
  if (!data[view].length) return <p className="hint">无{sections[view]}记录</p>
  if (view === 'evidence')
    return data.evidence.map((item, i) => (
      <article key={i}>
        <header>
          <FileCode2 size={14} />
          <code>
            {item.path}
            {refLabel(item.start, item.end)}
          </code>
          {data.pinned_paths?.includes(item.path) && <Pin size={13} aria-label="固定证据" />}
          {item.symbol && <small>{item.symbol}</small>}
        </header>
        <pre>{item.snippet}</pre>
      </article>
    ))
  if (view === 'import_edges')
    return data.import_edges.map(([from, to], i) => (
      <div key={i}>
        <code>{from}</code>
        <ArrowRight size={14} />
        <code>{to}</code>
      </div>
    ))
  return data[view].map((path, i) => (
    <div key={i}>
      <FileCode2 size={14} />
      <code>{path}</code>
    </div>
  ))
}

const lineLabel = (start: number, end: number) =>
  start === end ? '第 ' + start + ' 行' : '第 ' + start + '–' + end + ' 行'

function WindowDisclosure({ item }: { item: PinnedWindow }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  const { path, text, start, end, truncated, line_ranges: ranges } = item
  const line = ranges
    ? ranges.length + ' 段 · ' + ranges.map(([first, last]) => lineLabel(first, last)).join('、')
    : lineLabel(start, end)
  return (
    <div className="pin-window">
      <button
        type="button"
        aria-expanded={open}
        aria-label={'查看固定窗口 ' + path}
        aria-controls={open ? id : undefined}
        aria-describedby={id + '-info'}
        onClick={() => setOpen(!open)}
      >
        <code>{path}</code>
        <small id={id + '-info'}>
          {line} · {codePoints(text).toLocaleString('en-US')} 字符 · {truncated ? '局部窗口' : '全文'}
        </small>
        <ChevronDown size={15} />
      </button>
      {open && (
        <section id={id} aria-label={'固定窗口 ' + path}>
          {ranges ? (
            <>
              <p>本次编辑与修正窗口不含段间省略的源码，不能跨段替换。规划片段另列。</p>
              {text.split(gap).map((piece, index) => {
                const label = lineLabel(...ranges[index])
                return (
                  <div key={label}>
                    <p>{label}</p>
                    <pre tabIndex={0} aria-label={'固定原文 ' + path + ' ' + label}>
                      {piece}
                    </pre>
                  </div>
                )
              })}
            </>
          ) : (
            <>
              {truncated && <p>仅保留以下连续原文，首尾可能是行内片段。</p>}
              <pre tabIndex={0} aria-label={'固定原文 ' + path}>
                {text}
              </pre>
            </>
          )}
        </section>
      )}
    </div>
  )
}
export function PreviewPanel({
  data,
  historical = false,
}: {
  data: ContextPreview
  historical?: boolean
}) {
  const [view, setView] = useState<Section>('evidence')
  const panel = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!historical) {
      panel.current?.focus({ preventScroll: true })
      panel.current?.scrollIntoView({ block: 'nearest' })
    }
  }, [historical])
  const allowed = data.file_count - data.excluded_paths.length
  const label = historical ? '任务外发清单' : '外发预览'
  return (
    <section className="context-preview" aria-label={label} tabIndex={-1} ref={panel}>
      <header>
        <h3>
          <ShieldCheck size={17} />
          {label}
        </h3>
        <small>{historical ? '提交时确认的范围' : '仅预览 · 未调用模型'}</small>
      </header>
      <p className="destination">
        协议 {data.provider} <span> / </span> 模型 <b>{data.model}</b>
      </p>
      <p className="hint">
        快照 {data.file_count} 个文件，排除 {data.excluded_paths.length}{' '}
        个。规划阶段发送任务描述、下方片段、候选路径、候选测试和导入关系。
      </p>
      {!!data.pinned_paths?.length && (
        <section className="context-pins" aria-label="固定关注文件">
          <strong>
            <Pin size={14} />
            固定关注文件 · {data.pinned_paths.length}
          </strong>
          {data.pinned_paths.map((path) => {
            const item = data.pinned_windows?.find((w) => w.path === path)
            return item && <WindowDisclosure key={path} item={item} />
          })}
          <p>
            优先作为规划证据，并为编辑与修正保留上下文，每个文件最多{' '}
            {data.limits.per_file.toLocaleString('en-US')}{' '}
            字符。总预算不增加，其他候选仍可入选，不强制修改。
          </p>
        </section>
      )}
      <nav aria-label="外发清单分类">
        {(Object.keys(sections) as Section[]).map((key) => (
          <button
            type="button"
            key={key}
            aria-label={sections[key]}
            aria-pressed={view === key}
            onClick={() => setView(key)}
          >
            {sections[key]}
            <small>{data[key].length}</small>
          </button>
        ))}
      </nav>
      <div
        key={view}
        className="context-entries"
        role="region"
        aria-label={sections[view] + '明细'}
        tabIndex={0}
      >
        <Entries view={view} data={data} />
      </div>
      <p className="hint">
        编辑阶段仅可从 {data.inventory.length} 个候选路径中读取并外发最多{' '}
        <b>{data.limits.files} 个文件</b>、合计{' '}
        <b>{data.limits.characters.toLocaleString('en-US')} 字符</b>，单文件不超过{' '}
        {data.limits.per_file.toLocaleString('en-US')} 字符。
        {allowed > data.inventory.length && '候选清单只包含部分未排除文件。'}
      </p>
      <p className="context-notice">
        未排除文件的内容仍可能引用被排除的路径或信息。重试沿用同一外发范围。
        {historical && '清单表示授权范围，不代表每个候选文件都已发送。'}
      </p>
      <details className="scope-digest">
        <summary>
          范围摘要 <code>{data.digest.slice(0, 12)}</code>
          <ChevronDown size={14} />
        </summary>
        <div>
          快照版本 <code>{data.revision}</code>
        </div>
        <div>
          外发摘要 <code>{data.digest}</code>
        </div>
      </details>
    </section>
  )
}

export function TaskContextDialog({ task, close }: { task: Task; close: () => void }) {
  const api = useApi()
  const query = useQuery({
    queryKey: ['task-context', task.id, task.context_digest],
    queryFn: ({ signal }) => api.taskContext(task.id, signal),
    enabled: task.mode === 'remote' && !!task.context_digest,
    staleTime: Infinity,
    gcTime: 0,
  })
  return (
    <Dialog title="任务外发范围" large close={close}>
      <p className="review-prompt context-prompt">{task.prompt}</p>
      {query.isPending ? (
        <Busy label="正在读取外发范围" />
      ) : query.error ? (
        <Problem error={query.error} retry={() => query.refetch()} />
      ) : query.data.digest !== task.context_digest ||
        !validPins(query.data, query.data.pinned_paths ?? []) ? (
        <p className="warning" role="alert">
          该清单与任务记录的摘要不一致，或固定窗口校验失败，请刷新重试。
        </p>
      ) : (
        <PreviewPanel data={query.data} historical />
      )}
    </Dialog>
  )
}
