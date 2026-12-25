import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  CircleAlert,
  CircleMinus,
  FileCode2,
  GitCompareArrows,
  LoaderCircle,
  ShieldCheck,
} from 'lucide-react'
import {
  ApiError,
  useApi,
  type Repo,
  type Task,
  type TransplantResult,
  type TransplantInput,
} from './api'
import { Dialog, Problem } from './ui'
import { parseDiff } from './diff'
import { DiffFile } from './Code'

type Props = { task: Task; repo: Repo; repos: Repo[]; close: () => void }
const outcomes = {
  ready: ['可试应用', '已计算出相对目标快照的差异。若要采用，请另行评审并运行测试。'],
  already_applied: ['已应用', '目标中已包含这些变更，无需重复应用。'],
  conflict: ['存在冲突', '部分片段无法安全定位，未生成试算差异，请核对目标版本。'],
  blocked: ['未通过检查', '当前变更未满足试应用条件，未生成可用差异。'],
}
const fileStatuses = {
  exact: '原位匹配',
  relocated: '位置调整',
  already_applied: '已存在',
  conflict: '存在冲突',
  missing: '文件缺失',
}
const hunkStatuses = {
  exact: '原位匹配',
  relocated: '已重新定位',
  already_applied: '已存在',
  missing: '未找到原文',
  ambiguous: '多处匹配',
  overlap: '区块重叠',
  changed: '原文已变更',
}
const checkStatuses = { passed: '通过', failed: '未通过', skipped: '已跳过' }

function validate(data: TransplantResult, input: TransplantInput) {
  const bound = (Object.keys(input) as (keyof TransplantInput)[]).every((k) => data[k] === input[k])
  const number = (n: number) => Number.isSafeInteger(n) && n >= 0
  const valid =
    bound &&
    Object.hasOwn(outcomes, data.status) &&
    typeof data.diff === 'string' &&
    Array.isArray(data.checks) &&
    data.checks.every(
      (c) =>
        Object.hasOwn(checkStatuses, c.status) &&
        typeof c.name === 'string' &&
        typeof c.detail === 'string',
    ) &&
    Array.isArray(data.files) &&
    data.files.every(
      (file) =>
        typeof file.path === 'string' &&
        Object.hasOwn(fileStatuses, file.status) &&
        Array.isArray(file.hunks) &&
        file.hunks.every(
          (h) =>
            Object.hasOwn(hunkStatuses, h.status) &&
            number(h.base_line) &&
            (h.target_line === null || number(h.target_line)) &&
            number(h.before_lines) &&
            number(h.after_lines),
        ),
    ) &&
    (data.reason === null || typeof data.reason === 'string') &&
    (data.status === 'ready'
      ? !!data.diff.trim() &&
        !!data.result_revision?.trim() &&
        !data.checks.some((c) => c.status === 'failed')
      : !data.diff && data.result_revision === null)
  if (!valid) throw new Error('试算结果与当前快照、补丁或检查状态不一致。请更新快照后重试。')
}

function Result({ data }: { data: TransplantResult }) {
  const [title, explanation] = outcomes[data.status]
  const Icon =
    data.status === 'ready'
      ? CheckCircle2
      : data.status === 'already_applied'
        ? CircleMinus
        : CircleAlert
  const patches = parseDiff(data.diff)
  return (
    <section aria-label="试应用结果" className="trial-result">
      <div className={'trial-verdict ' + data.status}>
        <strong role="status">
          <Icon aria-hidden="true" size={17} />
          {title}
        </strong>
        <p>{explanation}</p>
        {data.reason && <p>{data.reason}</p>}
        {data.result_revision && (
          <p>
            预计版本 <code>{data.result_revision}</code>
          </p>
        )}
      </div>
      <section aria-label="区块定位">
        <h3>
          区块定位 <small>{data.files.length} 个文件</small>
        </h3>
        {data.files.map((file, i) => (
          <details open key={i} className="trial-file">
            <summary>
              <ChevronDown size={14} />
              <FileCode2 size={15} />
              <code>{file.path}</code>
              <b>{fileStatuses[file.status]}</b>
            </summary>
            {file.hunks.map((h, j) => (
              <div key={j} className="trial-hunk">
                <span>区块 {j + 1}</span>
                <div>
                  基线 L{h.base_line}
                  <ArrowRight size={13} />
                  {h.target_line === null ? '目标未定位' : '目标 L' + h.target_line}
                </div>
                <small>
                  {h.before_lines} 行 → {h.after_lines} 行
                </small>
                <b>{hunkStatuses[h.status]}</b>
              </div>
            ))}
            {!file.hunks.length && <p>无可展示的区块位置。</p>}
          </details>
        ))}
        {!data.files.length && <p>无区块记录。</p>}
      </section>
      {data.checks.length > 0 && (
        <section className="trial-checks" aria-label="静态检查">
          <h3>
            <ShieldCheck size={16} />
            静态检查 <small>不等于测试通过</small>
          </h3>
          {data.checks.map((check, i) => (
            <div key={i}>
              <strong>{check.name}</strong>
              <b className={check.status}>{checkStatuses[check.status]}</b>
              {check.detail && <p>{check.detail}</p>}
            </div>
          ))}
        </section>
      )}
      {data.status === 'ready' && (
        <section className="trial-diff" aria-label="预览差异">
          <h3>
            预览差异 <small>目标快照 → 预计版本</small>
          </h3>
          {patches.length ? (
            patches.map((file, i) => <DiffFile file={file} key={i} />)
          ) : (
            <pre className="panel fallback">{data.diff}</pre>
          )}
        </section>
      )}
    </section>
  )
}

function Run({ id, input, baseId }: { id: string; input: TransplantInput | null; baseId: string }) {
  const client = useQueryClient()
  const api = useApi()
  const active = useRef<AbortController | null>(null)
  const [state, setState] = useState<{ pending?: boolean; data?: TransplantResult; error?: Error }>({})
  useEffect(
    () => () => {
      active.current?.abort()
      active.current = null
    },
    [],
  )
  async function run() {
    if (!input || active.current) return
    const controller = new AbortController()
    active.current = controller
    setState({ pending: true })
    try {
      const data = await api.transplant(id, input, controller.signal)
      if (active.current !== controller) return
      validate(data, input)
      setState({ data })
    } catch (error) {
      if (active.current !== controller) return
      setState({ error: error instanceof Error ? error : new Error('试算失败，请稍后再试。') })
      if (error instanceof ApiError && [404, 409].includes(error.status)) {
        void client.invalidateQueries({ queryKey: ['repos'] })
        void client.invalidateQueries({ queryKey: ['tasks'] })
        void client.invalidateQueries({ queryKey: ['task', baseId, id] })
      }
    } finally {
      if (active.current === controller) active.current = null
    }
  }
  return (
    <>
      <button
        type="button"
        aria-label="开始试算"
        className="btn primary trial-run"
        onClick={run}
        disabled={!input || state.pending}
      >
        {state.pending ? <LoaderCircle className="spin" size={15} /> : <GitCompareArrows size={15} />}
        {state.pending ? '正在试算…' : '开始试算'}
      </button>
      {state.error && <Problem error={state.error} />}
      {state.data && <Result data={state.data} />}
    </>
  )
}

export function TransplantDialog({ task, repo, repos, close }: Props) {
  const [targetId, setTargetId] = useState('')
  const options = repos.filter((r) => r.id !== repo.id)
  const target = options.find((r) => r.id === targetId)
  const approved =
    task.status === 'approved' &&
    task.repo_id === repo.id &&
    task.review?.decision === 'approve' &&
    !!task.review.patch_sha256 &&
    !!task.review.base_revision &&
    task.review.base_revision === repo.revision
  const input: TransplantInput | null =
    target && approved && task.review?.patch_sha256
      ? {
          target_id: target.id,
          target_revision: target.revision,
          base_revision: repo.revision,
          patch_sha256: task.review.patch_sha256,
        }
      : null
  return (
    <Dialog title="跨快照试应用" large close={close}>
      <div className="trial">
        <p>只读试算当前补丁在其他快照上的效果。不调用模型，不写入仓库，不沿用原审批。</p>
        <div className="trial-select">
          <span>原快照</span>
          <strong>{repo.name}</strong>
          <label htmlFor="trial-target">目标快照</label>
          <select
            id="trial-target"
            value={target?.id ?? ''}
            disabled={!approved || !options.length}
            onChange={(event) => setTargetId(event.target.value)}
          >
            <option value="">请选择工作区内的其他快照</option>
            {options.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name} · {item.revision.slice(0, 10)}
              </option>
            ))}
          </select>
        </div>
        <details className="trial-revisions">
          <summary className="trial-versions">
            <span>
              原版本 <code>{repo.revision.slice(0, 12)}</code>
            </span>
            {target && (
              <>
                <ArrowRight size={13} />
                <span>
                  目标版本 <code>{target.revision.slice(0, 12)}</code>
                </span>
              </>
            )}
            <small>
              完整版本 <ChevronDown size={13} />
            </small>
          </summary>
          <p>
            原版本 <code>{repo.revision}</code>
          </p>
          {target && (
            <p>
              目标版本 <code>{target.revision}</code>
            </p>
          )}
          {approved && (
            <p>
              补丁 SHA-256 <code>{task.review?.patch_sha256}</code>
            </p>
          )}
        </details>
        {!approved ? (
          <p className="warning">审批缺少补丁摘要或基线版本不匹配，无法试算。</p>
        ) : !options.length ? (
          <p className="warning">工作区中暂无其他快照。请先导入或选择其他快照后再试。</p>
        ) : targetId && !target ? (
          <p className="warning">目标快照已不可用，请重新选择。</p>
        ) : null}
        {/* Changing either revision unmounts the run and aborts any in-flight response. */}
        <Run key={JSON.stringify([task.id, input])} id={task.id} baseId={repo.id} input={input} />
      </div>
    </Dialog>
  )
}
