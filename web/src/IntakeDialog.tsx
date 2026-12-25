import { useMutation } from '@tanstack/react-query'
import { useState, useRef, useEffect } from 'react'
import { GitCommitHorizontal, ScanLine } from 'lucide-react'
import {
  requestKey,
  type Task,
  ApiError,
  useApi,
  producers,
  type Repo,
  type IntakeInput,
  type IntakePreview,
} from './api'
import { IntakeReportView } from './IntakeReport'
import { Dialog, Problem } from './ui'
import { inspectDraft, bindPreview, patchFile, sampleIntake } from './intake'
import './intake.css'

// Only opaque per-preview identifiers survive a lost response. They never leave this API identity.
const uncertain = new WeakMap<ReturnType<typeof useApi>, Map<string, string>>()
type Props = { repo: Repo; actor: string; close: () => void; done: (task: Task) => void }
export function IntakeDialog({ repo, actor, close, done }: Props) {
  const api = useApi()
  const [input, setInput] = useState<IntakeInput>({
    repo_id: repo.id,
    revision: repo.revision,
    producer: 'other',
    prompt: '',
    patch: '',
  })
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<Error>()
  const [report, setReport] = useState<IntakePreview>()
  const request = useRef<AbortController | null>(null)
  const [reading, setReading] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const readId = useRef(0)
  useEffect(
    () => () => {
      readId.current++
    },
    [],
  )
  async function read(file: File) {
    edit({})
    const id = ++readId.current
    setReading(true)
    try {
      const patch = await patchFile(file)
      if (id === readId.current) edit({ patch })
    } catch (e) {
      if (id === readId.current) setError(e instanceof Error ? e : new Error('文件读取失败。'))
    } finally {
      if (id === readId.current) setReading(false)
    }
  }
  useEffect(() => () => request.current?.abort(), [])
  const draft = inspectDraft(input)
  const [confirmed, confirm] = useState(false)
  const submit = useMutation({
    retry: false,
    networkMode: 'always',
    gcTime: 0,
    mutationFn: async (data: IntakePreview) => {
      const cache = uncertain.get(api) ?? new Map<string, string>()
      uncertain.set(api, cache)
      const key = cache.get(data.ticket) ?? requestKey()
      cache.set(data.ticket, key)
      const result = await api.submitIntake({ ...input, prompt: input.prompt.trim() }, data.ticket, key)
      if (
        !result ||
        typeof result.id !== 'string' ||
        !/^[0-9a-f]{32}$/.test(result.id) ||
        result.repo_id !== repo.id ||
        result.requested_by !== actor ||
        result.mode !== 'external' ||
        result.prompt !== input.prompt.trim() ||
        result.diff !== data.diff ||
        !['pending_review', 'approved', 'rejected'].includes(result.status)
      )
        throw new Error('提交结果与预览不符，请核对任务列表后重试。')
      cache.delete(data.ticket)
      return result
    },
    onError: (err, data) => {
      if (err instanceof ApiError && (err.status === 409 || err.status === 422)) {
        uncertain.get(api)?.delete(data.ticket)
        confirm(false)
        setReport(undefined)
        setError(err)
      }
    },
  })
  function invalidate() {
    confirm(false)
    submit.reset()
    setReport(undefined)
    setError(undefined)
  }
  function edit(fields: Partial<Pick<IntakeInput, 'prompt' | 'producer' | 'patch'>>) {
    readId.current++
    setReading(false)
    request.current?.abort()
    setPending(false)
    invalidate()
    setInput((current) => ({ ...current, ...fields }))
  }
  async function preview() {
    if (!draft.ready || reading || pending || submit.isPending) return
    request.current?.abort()
    const controller = (request.current = new AbortController())
    setPending(true)
    invalidate()
    try {
      const result = await bindPreview(
        await api.previewIntake({ ...input, prompt: input.prompt.trim() }, controller.signal),
        repo,
        input,
      )
      if (!controller.signal.aborted) setReport(result)
    } catch (err) {
      if (!controller.signal.aborted)
        setError(err instanceof Error ? err : new Error('预览失败，请重试。'))
    } finally {
      if (!controller.signal.aborted) setPending(false)
    }
  }
  return (
    <Dialog title="导入补丁" close={close} busy={submit.isPending} large>
      <form
        className="intake"
        onSubmit={(e) => {
          e.preventDefault()
          void preview()
        }}
      >
        <fieldset className="intake-fields" disabled={submit.isPending}>
          <div className="repo-ref">
            <GitCommitHorizontal size={16} />
            <strong>{repo.name}</strong>
            <code title={repo.revision}>{repo.revision.slice(0, 12)}</code>
          </div>
          <p className="hint">
            补丁将提交至当前工作区做静态检查。不调用模型，不运行补丁中的代码，也不修改原仓库。
          </p>
          <div className="intake-actions">
            <input
              type="file"
              ref={fileRef}
              hidden
              accept=".patch,.diff,text/x-diff,text/plain"
              aria-label="选择补丁文件"
              onChange={(e) => {
                const file = e.currentTarget.files?.[0]
                e.currentTarget.value = ''
                if (file) void read(file)
              }}
            />
            <button type="button" className="btn" onClick={() => fileRef.current?.click()}>
              {input.patch ? '用文件替换差异' : '选择补丁文件'}
            </button>
            {repo.sample && !input.patch && !input.prompt && (
              <button type="button" className="link" onClick={() => edit(sampleIntake)}>
                填入示例
              </button>
            )}
            <small role="status">{reading ? '正在读取…' : 'UTF-8 · .diff / .patch'}</small>
          </div>
          <label className="field">
            补丁来源（自行声明）
            <select
              value={input.producer}
              onChange={(e) => edit({ producer: e.target.value as IntakeInput['producer'] })}
            >
              {Object.entries(producers).map(([id, label]) => (
                <option value={id} key={id}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>
              变更说明 <small>{draft.length} / 1,500</small>
            </span>
            <textarea
              aria-label="变更说明"
              rows={2}
              placeholder="这份补丁要解决什么问题？"
              value={input.prompt}
              onChange={(e) => edit({ prompt: e.target.value })}
            />
          </label>
          <label className="field">
            <span>
              Git 差异 <small>{draft.size.toLocaleString('en-US')} / 65,536 B</small>
            </span>
            <textarea
              className="intake-source"
              aria-label="Git 差异"
              placeholder="粘贴 git diff 的输出（最多修改 4 个已有文件）"
              rows={6}
              spellCheck={false}
              dir="ltr"
              value={input.patch}
              onChange={(e) => edit({ patch: e.target.value })}
            />
          </label>
          {draft.problem && (
            <p className="warning" role="alert">
              {draft.problem}
            </p>
          )}
          {error && <Problem error={error} />}
          <footer>
            <button className="btn" type="button" onClick={close}>
              取消
            </button>
            <button className="btn primary" type="submit" disabled={!draft.ready || reading || pending}>
              <ScanLine size={15} />
              {pending ? '正在核对…' : '预览补丁'}
            </button>
          </footer>
        </fieldset>
        {report && <IntakeReportView data={report} />}
        {report?.submittable && (
          <>
            <label className="intake-confirm">
              <input
                type="checkbox"
                checked={confirmed}
                disabled={submit.isPending}
                onChange={(e) => confirm(e.target.checked)}
              />
              我已核对变更和风险提示，确认提交这份规范补丁。送审不会自动合并。
            </label>
            {submit.error && <Problem error={submit.error} />}
            <footer>
              <button
                type="button"
                disabled={!confirmed || submit.isPending}
                className="btn primary"
                onClick={() => submit.mutate(report, { onSuccess: done })}
              >
                {submit.isPending ? '正在送审…' : '提交独立评审'}
              </button>
            </footer>
          </>
        )}
      </form>
    </Dialog>
  )
}
