import { useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  BookMarked,
  Check,
  Cloud,
  FileArchive,
  FileSearch,
  FlaskConical,
  FolderGit2,
  Plus,
  X,
} from 'lucide-react'
import {
  ApiError,
  example,
  requestKey,
  useApi,
  type Session,
  type Task,
  type Repo,
  type SubmitTask,
} from './api'
import { CoverageCheck } from './CoverageCheck'
import { ScopeEditor, PreviewPanel, usePreview } from './ContextPreview'
import { useIntakeProof, ProofSummary } from './IntakeProof'
import { useThreads } from './Discussion'
import { QuotaPanel, useRefreshQuota } from './Quota'
import { Dialog, Problem, roleName } from './ui'

type Close = { close: () => void }

export function PickRepo({
  repos,
  current,
  select,
  upload,
  close,
}: { repos: Repo[]; current?: Repo; select: (repo: Repo) => void; upload?: () => void } & Close) {
  return (
    <Dialog title="切换仓库" close={close}>
      <div className="select-list">
        {repos.map((repo) => (
          <button key={repo.id} onClick={() => select(repo)}>
            <FolderGit2 size={19} />
            <span className="select-text">
              <strong>{repo.name}</strong>
              <small>
                {repo.files.length} 个文件 · {repo.revision.slice(0, 8)} {repo.sample && '· 示例'}
              </small>
            </span>
            {repo.id === current?.id && <Check className="blue" size={17} />}
          </button>
        ))}
        {!repos.length && <p className="empty">还没有仓库</p>}
      </div>
      {upload && (
        <footer>
          <button className="btn primary" onClick={upload}>
            <Plus size={16} />
            导入仓库
          </button>
        </footer>
      )}
    </Dialog>
  )
}

export function Upload({ close, done }: { done: (repo: Repo) => void } & Close) {
  const api = useApi()
  const [file, setFile] = useState<File>()
  const [name, setName] = useState('')
  const invalid =
    file && (!file.name.toLowerCase().endsWith('.zip') || file.size > 8 * 1024 * 1024 || file.size <= 0)
  const upload = useMutation({
    mutationFn: () => {
      const data = new FormData()
      data.append('file', file!)
      if (name.trim()) data.append('name', name.trim())
      return api.upload(data)
    },
    onSuccess: done,
  })
  return (
    <Dialog title="导入仓库" close={close} busy={upload.isPending}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (file && !invalid && !upload.isPending) upload.mutate()
        }}
      >
        <label className="dropzone">
          <FileArchive size={25} />
          <strong>{file?.name || '选择 ZIP 文件或拖到这里'}</strong>
          <small>{file ? (file.size / 1024).toFixed(1) + ' KiB' : '源代码压缩包 · 最大 8 MiB'}</small>
          <input
            type="file"
            accept=".zip,application/zip"
            required
            disabled={upload.isPending}
            onChange={(e) => {
              setFile(e.target.files?.[0])
              upload.reset()
            }}
          />
        </label>
        {invalid && (
          <p className="warning" role="alert">
            请选择不超过 8 MiB 的非空 ZIP 文件。
          </p>
        )}
        <label className="field">
          仓库名称（可选）
          <input
            value={name}
            maxLength={64}
            placeholder="默认使用压缩包名称"
            disabled={upload.isPending}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <p className="hint">
          请先移除密钥及敏感信息。最多 300 个 UTF-8 源文件，单个文件不超过 128 KiB，合计不超过 2
          MiB。导入本身不调用模型。
        </p>
        {upload.error && <Problem error={upload.error} />}
        <footer>
          <button className="btn" type="button" disabled={upload.isPending} onClick={close}>
            取消
          </button>
          <button className="btn primary" disabled={!file || invalid || upload.isPending}>
            {upload.isPending ? '正在索引…' : '导入并索引'}
          </button>
        </footer>
      </form>
    </Dialog>
  )
}

type ScopeDraft = { parent: Task; excluded: string[]; pinned: string[] }
type RevisionDraft = ScopeDraft & { refresh: () => void }
function sameFiles(current: string[], original: string[]) {
  const wanted = new Set(original)
  return current.length === wanted.size && current.every((path) => wanted.has(path))
}
// Keep only opaque identifiers, scoped to the authenticated API instance.
// A transport failure may hide a successful create even after the dialog closes.
const uncertainCreates = new WeakMap<ReturnType<typeof useApi>, Map<string, string>>()
function comparable(text: string) {
  return text.normalize('NFC').replace(/\s+/g, '')
}
export function Composer({
  repo,
  session,
  done,
  close,
  configure,
  revision,
  rescope,
}: {
  repo: Repo
  session: Session
  done: (task: Task) => void
  configure?: () => void
  revision?: RevisionDraft
  rescope?: ScopeDraft
} & Close) {
  const api = useApi()
  const draft = revision ?? rescope
  const localReady = session.local_models && session.remote_enabled
  // The session notification can arrive just after returning from model setup.
  // Follow the current default until the user explicitly chooses a mode.
  const [choice, setMode] = useState<SubmitTask['mode']>()
  const mode = choice ?? (repo.sample && !draft && !localReady ? 'demo' : 'remote')
  const [prompt, setPrompt] = useState(draft?.parent.prompt ?? '')
  const [excluded, setExcluded] = useState<string[]>(draft?.excluded ?? [])
  const [pinned, setPinned] = useState<string[]>(draft?.pinned ?? [])
  const [consent, setConsent] = useState(false)
  const key = useRef('')
  const preview = usePreview(repo, rescope?.parent.context_digest)
  const [fromCheck, setFromCheck] = useState(false)
  const refreshQuota = useRefreshQuota(session)
  const scope = preview.data
  const remote = mode === 'remote'
  const value = prompt.trim()
  const unchanged =
    !!draft &&
    comparable(value) === comparable(draft.parent.prompt) &&
    (!rescope || (sameFiles(excluded, rescope.excluded) && sameFiles(pinned, rescope.pinned)))
  const eligible =
    !rescope ||
    (!revision &&
      !session.demo &&
      session.role === 'developer' &&
      session.actor === rescope.parent.requested_by &&
      rescope.parent.repo_id === repo.id &&
      rescope.parent.mode === 'remote' &&
      rescope.parent.status === 'failed')
  const canPreview =
    eligible &&
    !unchanged &&
    remote &&
    session.remote_enabled &&
    value.length >= 5 &&
    excluded.length < repo.files.length &&
    pinned.length <= 2 &&
    pinned.every((path) => !excluded.includes(path) && repo.files.some((file) => file.path === path))
  const blocked = remote ? !canPreview || !scope || !consent : !repo.sample
  const submit = useMutation({
    retry: false,
    networkMode: 'always',
    mutationFn: async (input: SubmitTask) => {
      key.current ||= requestKey()
      if (revision) {
        const { parent } = revision
        if (input.mode !== 'remote' || !parent.rejection_digest)
          throw new Error('原任务记录已变化，请返回后重试。')
        const child = await api.revise(parent.id, input, parent.rejection_digest, key.current)
        if (
          !child.id ||
          child.id === parent.id ||
          child.revision_of !== parent.id ||
          child.repo_id !== repo.id ||
          child.mode !== 'remote' ||
          child.requested_by !== parent.requested_by
        )
          throw new ApiError(0, '返修任务与原任务不匹配，请核对记录后重试。')
        return child
      }
      if (rescope) {
        const { parent } = rescope
        if (!eligible || input.mode !== 'remote') throw new Error('原任务记录已变化，请返回后重试。')
        const requests = uncertainCreates.get(api) ?? new Map<string, string>()
        uncertainCreates.set(api, requests)
        const scopeKey = parent.id + ':' + input.context_digest
        key.current = requests.get(scopeKey) ?? key.current
        requests.set(scopeKey, key.current)
        try {
          const task = await api.create(input, key.current)
          if (
            typeof task?.id !== 'string' ||
            !task.id.trim() ||
            task.id === parent.id ||
            task.repo_id !== input.repo_id ||
            task.requested_by !== parent.requested_by ||
            task.mode !== 'remote' ||
            task.context_digest !== input.context_digest ||
            task.prompt !== input.prompt ||
            task.retry_of != null ||
            task.revision_of != null
          )
            throw new ApiError(0, '创建结果与新任务不匹配，请核对记录后重试。')
          requests.delete(scopeKey)
          return task
        } catch (error) {
          if (error instanceof ApiError && (error.status === 409 || error.status === 422))
            requests.delete(scopeKey)
          throw error instanceof ApiError ? error : new ApiError(0, '提交结果未确认，请核对记录后重试。')
        }
      }
      return api.create(input, key.current)
    },
    // A task-bound draft must not redirect after its dialog unmounts.
    onSuccess: draft ? undefined : done,
    onSettled: (_value, _error, input) => {
      if (input.mode === 'remote') refreshQuota()
    },
    onError: (error) => {
      // Stale scope or an invalid request requires a fresh preview and new consent.
      // A transport failure does not: an uncertain retry needs the same idempotency key.
      if (remote && error instanceof ApiError && (error.status === 409 || error.status === 422)) {
        invalidateAuthorization()
        if (error.status === 409) revision?.refresh()
      }
    },
  })
  function invalidateAuthorization() {
    key.current = ''
    preview.reset()
    setConsent(false)
  }
  function changed() {
    setFromCheck(false)
    invalidateAuthorization()
    submit.reset()
  }
  function switchMode(next: SubmitTask['mode']) {
    if (mode === next) return
    changed()
    setMode(next)
  }
  function submitTask() {
    if (blocked || submit.isPending) return
    if (!remote) {
      submit.mutate({ repo_id: repo.id, mode: 'demo', prompt: example })
    } else if (scope && consent) {
      submit.mutate(
        {
          repo_id: repo.id,
          mode: 'remote',
          prompt: value,
          excluded_paths: scope.excluded_paths,
          ...(scope.pinned_paths?.length && { pinned_paths: scope.pinned_paths }),
          context_digest: scope.digest,
          confirm_remote: true,
        },
        draft ? { onSuccess: done } : undefined,
      )
    }
  }
  return (
    <Dialog
      title={revision ? '发起返修' : rescope ? '调整范围新建' : '新建任务'}
      close={close}
      busy={submit.isPending}
      large={remote && session.remote_enabled}
    >
      <form
        className={remote ? 'remote-compose' : ''}
        onSubmit={(e) => {
          e.preventDefault()
          submitTask()
        }}
      >
        <div className="repo-ref">
          <BookMarked size={16} />
          <strong>{repo.name}</strong>
          <code>{repo.revision.slice(0, 8)}</code>
        </div>
        {revision ? (
          <>
            <section className="rev-comment" aria-label="驳回意见">
              <h3>
                驳回意见 <small>只读 · 不会自动外发</small>
              </h3>
              <p tabIndex={0}>{revision.parent.review?.comment}</p>
            </section>
            <p className="rev-notice">
              <Cloud size={15} />{' '}
              <span>
                远程 Agent
                将从原快照重新执行，不会续跑或沿用旧补丁。已带入原排除项和固定文件，请重新预览并授权。
              </span>
            </p>
          </>
        ) : rescope ? (
          <p className="rev-notice" role="note">
            <Cloud size={15} />
            <span>
              <strong>独立创建远程任务</strong>
              ，不覆盖原任务，也不会自动重试。已带入原需求、排除项和固定文件，未沿用授权。修改后请重新预览并确认外发范围。
            </span>
          </p>
        ) : (
          <div className="modes">
            {repo.sample && (
              <button
                type="button"
                disabled={submit.isPending}
                aria-pressed={!remote}
                onClick={() => switchMode('demo')}
              >
                <FlaskConical size={17} />
                示例回放
              </button>
            )}
            <button
              type="button"
              disabled={submit.isPending || !session.remote_enabled}
              aria-pressed={remote}
              onClick={() => switchMode('remote')}
            >
              <Cloud size={17} />
              远程 Agent
            </button>
          </div>
        )}
        {configure && !session.remote_enabled && (
          <div className="model-shortcut">
            <span>连接模型后，可让远程 Agent 按你的需求生成补丁。</span>
            <button
              type="button"
              className="link"
              aria-haspopup="dialog"
              disabled={submit.isPending}
              onClick={configure}
            >
              设置模型 <ArrowRight size={14} />
            </button>
          </div>
        )}
        {remote && localReady && (
          <p className="model-current">
            本次会话使用 <b>{session.model}</b>
          </p>
        )}
        {remote && session.remote_enabled ? (
          <>
            <label className="field">
              任务描述
              <textarea
                required
                minLength={5}
                maxLength={1500}
                rows={3}
                placeholder="说明预期行为、限制和测试要求…"
                value={prompt}
                disabled={submit.isPending}
                onChange={(e) => {
                  changed()
                  setPrompt(e.target.value)
                }}
              />
            </label>
            <div className="hint between">
              <span className={unchanged ? 'rev-required' : undefined}>
                {!eligible
                  ? '原任务记录已变化，请返回后重试。'
                  : unchanged
                    ? rescope
                      ? '请修改需求或外发范围，仅调整空白或顺序不算修改。'
                      : '请修改需求，仅调整空白不算修改。'
                    : '请勿输入密钥及敏感信息'}
              </span>
              <span>{prompt.length} / 1500</span>
            </div>
            <QuotaPanel session={session} />
            <ScopeEditor
              repo={repo}
              excluded={excluded}
              pinned={pinned}
              disabled={submit.isPending}
              change={(paths, pins) => {
                changed()
                setExcluded(paths)
                setPinned(pins)
              }}
            />
            {scope ? (
              <>
                <PreviewPanel data={scope} />
                <CoverageCheck
                  key={scope.digest}
                  repo={repo}
                  scope={scope}
                  prompt={value}
                  disabled={submit.isPending}
                  pin={(path) => {
                    if (
                      submit.isPending ||
                      pinned.length >= 2 ||
                      pinned.includes(path) ||
                      excluded.includes(path)
                    )
                      return
                    changed()
                    setPinned([...pinned, path].sort())
                    setFromCheck(true)
                  }}
                />
                <label className="consent">
                  <input
                    type="checkbox"
                    aria-label="同意远程外发"
                    required
                    checked={consent}
                    onChange={(e) => setConsent(e.target.checked)}
                    disabled={submit.isPending}
                  />
                  <span>
                    我同意按以上范围将任务描述及相关源码发送至远程模型{' '}
                    <b>
                      {localReady && scope.provider + ' / '}
                      {scope.model}
                    </b>
                    ，可能产生费用。
                  </span>
                </label>
              </>
            ) : (
              <>
                {fromCheck && (
                  <p className="coverage-notice" role="status">
                    已固定候选文件，请重新预览并确认外发范围。
                  </p>
                )}
                <div className="preview-launch">
                  <p className="hint">
                    预览仅在当前服务检索，不调用远程模型。修改需求或范围后需重新确认。
                  </p>
                  <button
                    type="button"
                    className="btn"
                    autoFocus={fromCheck}
                    disabled={!canPreview || preview.pending || submit.isPending}
                    onClick={() => {
                      setFromCheck(false)
                      submit.reset()
                      void preview.request(value, excluded, pinned)
                    }}
                  >
                    <FileSearch size={15} />
                    {preview.pending ? '正在预览…' : '预览外发内容'}
                  </button>
                </div>
                {preview.error && <Problem error={preview.error} />}
              </>
            )}
          </>
        ) : remote ? (
          !configure && (
            <p className="warning">
              当前服务未启用远程模型。可浏览和搜索本仓库，或切换至示例仓库回放任务。
            </p>
          )
        ) : (
          <>
            <label className="field">
              示例任务
              <textarea rows={3} readOnly value={example} />
            </label>
            <p className="hint">
              回放固定的示例流程，不调用模型。
              {!configure && !session.remote_enabled && '当前服务未启用远程 Agent。'}
            </p>
          </>
        )}
        {submit.error && <Problem error={submit.error} />}
        {draft &&
          submit.error instanceof ApiError &&
          (submit.error.status === 0 || submit.error.status >= 500) && (
            <p className="hint">提交结果未确认。保留当前需求及范围再次提交，将使用同一个请求标识。</p>
          )}
        <footer>
          <button className="btn" type="button" disabled={submit.isPending} onClick={close}>
            取消
          </button>
          <button className="btn primary" disabled={blocked || submit.isPending}>
            {submit.isPending
              ? '正在提交…'
              : revision
                ? '提交返修'
                : remote
                  ? '提交远程任务'
                  : '开始回放'}
            <ArrowRight size={15} />
          </button>
        </footer>
      </form>
    </Dialog>
  )
}

export function Review({
  task,
  repo,
  done,
  close,
  refresh,
}: { task: Task; repo: Repo; done: (task: Task) => void; refresh: () => void } & Close) {
  const api = useApi()
  const [comment, setComment] = useState('')
  const failed = !task.diff || !task.checks.length || task.checks.some((c) => c.status === 'failed')
  const skipped = task.checks.some((c) => c.status === 'skipped') || !task.checks.length
  const { query, unresolved, writing } = useThreads(task)
  // A refreshed thread snapshot may block approval but must never change the chosen action.
  const [decision, setDecision] = useState<'approve' | 'reject'>(failed ? 'reject' : 'approve')
  const approve = decision === 'approve'
  const proof = useIntakeProof(task, repo, query.data?.patch_sha256)
  const cannotApprove =
    (task.mode === 'external' && (!proof.data || proof.loading)) ||
    failed ||
    unresolved > 0 ||
    !!query.error ||
    query.isFetching ||
    !query.data?.patch_sha256 ||
    writing
  const review = useMutation({
    mutationFn: () => api.review(task.id, decision, comment.trim(), approve ? query.data : undefined),
    onError: () => {
      refresh()
      if (task.diff) void query.refetch()
    },
  })
  const blocked =
    (approve && cannotApprove) || !comment.trim() || review.isPending || task.status !== 'pending_review'
  return (
    <Dialog title="评审变更" close={close} busy={review.isPending}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          if (!blocked) review.mutate(undefined, { onSuccess: done })
        }}
      >
        <p className="review-prompt">{task.prompt}</p>
        {task.mode === 'external' && <ProofSummary proof={proof} />}
        {failed ? (
          <p className="warning">补丁或检查结果缺失，或存在未通过的检查，只能驳回。</p>
        ) : (
          skipped && <p className="warning">验证不完整。请确认跳过的检查，并在合并前独立运行测试。</p>
        )}
        {task.diff && (
          <div className="thread-review">
            {query.isError
              ? '讨论读取失败，通过前需刷新。'
              : unresolved
                ? '有 ' + unresolved + ' 条讨论待解决。可先驳回，或返回代码变更处理讨论。'
                : query.data
                  ? '已核对 ' + query.data.threads.length + ' 条讨论，无待解决项。'
                  : '正在核对评审讨论…'}
            <button
              type="button"
              className="link"
              disabled={review.isPending || query.isFetching || writing}
              onClick={() => query.refetch()}
            >
              刷新讨论
            </button>
          </div>
        )}
        <div className="modes">
          <button
            disabled={cannotApprove || review.isPending}
            aria-pressed={approve}
            type="button"
            onClick={() => setDecision('approve')}
          >
            <Check size={16} />
            通过
          </button>
          <button
            disabled={review.isPending}
            aria-pressed={!approve}
            type="button"
            onClick={() => setDecision('reject')}
          >
            <X size={16} />
            驳回
          </button>
        </div>
        <label className="field">
          评审意见
          <textarea
            required
            maxLength={500}
            rows={4}
            value={comment}
            disabled={review.isPending}
            onChange={(e) => setComment(e.target.value)}
            placeholder="记录核验结论或需要修改的内容…"
          />
        </label>
        <p className="hint">
          {approve
            ? '通过后可下载补丁，发起人还可另建只读快照。不会修改原仓库、推送或合并。'
            : '驳回后将保留记录，不开放补丁下载。'}
        </p>
        {review.error && <Problem error={review.error} />}
        <footer>
          <button className="btn" type="button" disabled={review.isPending} onClick={close}>
            取消
          </button>
          <button className={'btn ' + (approve ? 'primary' : 'danger')} disabled={blocked}>
            {review.isPending ? '正在提交…' : approve ? '确认通过' : '确认驳回'}
          </button>
        </footer>
      </form>
    </Dialog>
  )
}

export function Account({
  session,
  logout,
  close,
  review,
  swap,
}: { session: Session; logout: () => void; review: boolean; swap: () => void } & Close) {
  return (
    <Dialog title={review ? '切换为评审人' : '当前身份'} close={close}>
      <p className="review-prompt">
        {session.workspace} · {session.actor}（{roleName[session.role]}）
      </p>
      <p className="hint">
        {review ? '变更需要独立的评审人确认。' : ''}
        {session.demo
          ? '此工作区支持切换演示身份，操作会以对应身份写入记录。'
          : '当前身份由访问密钥决定，更换身份需要重新登录。'}
      </p>
      <footer>
        <button className="btn" onClick={close}>
          取消
        </button>
        {session.demo ? (
          <button className="btn primary" onClick={swap}>
            切换为{session.role === 'developer' ? '评审人' : '开发者'}
          </button>
        ) : (
          <button className="btn primary" onClick={logout}>
            退出登录
          </button>
        )}
      </footer>
    </Dialog>
  )
}

export function Guide({
  session,
  close,
  challenge,
}: { session: Session; challenge: () => void } & Close) {
  return (
    <Dialog title="工作台指南" close={close}>
      <div className="guide">
        {session.demo && (
          <button className="guide-report lab-guide" onClick={challenge} aria-label="开始评审挑战">
            <strong>
              <BookMarked size={16} />
              开始评审挑战
              <ArrowRight size={16} />
            </strong>
            <span>先读需求与补丁，再揭晓容器测试和参考评审。5 道合成题，不写入真实审批。</span>
          </button>
        )}
        {session.demo && (
          <a
            className="guide-report"
            href="/agentbench-openai.html"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="查看 Agent 验收报告"
            aria-describedby="guide-report-note"
          >
            <strong>
              <FlaskConical size={16} aria-hidden="true" />
              查看 Agent 验收报告
              <ArrowUpRight size={16} aria-hidden="true" />
            </strong>
            <span id="guide-report-note">
              内置合成案例展示固定 HTTP 响应回归与 Docker
              隐藏行为测试，不代表模型准确率。在新标签页打开。
            </span>
          </a>
        )}
        {session.demo && (
          <a
            className="guide-report"
            href="/retrieval-lab.html"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="查看检索实验报告"
            aria-describedby="guide-retrieval-note"
          >
            <strong>
              <FileSearch size={16} aria-hidden="true" />
              查看检索实验报告
              <ArrowUpRight size={16} aria-hidden="true" />
            </strong>
            <span id="guide-retrieval-note">
              在合成仓库上对比三种检索模式的结果，不代表模型准确率。离线报告将在新标签页打开。
            </span>
          </a>
        )}
        <h3>01 · 选择代码快照</h3>
        <p>在左上角切换仓库。开发者可导入 ZIP；使用 Ctrl / ⌘ + K 搜索当前快照。</p>
        <h3>02 · 提交任务</h3>
        <p>
          示例仓库可以回放固定任务，不调用模型。
          {session.remote_enabled
            ? '远程任务可排除目录或文件。预览外发内容并确认后，才会发送相关源码至 ' +
              (session.model || '模型 API') +
              '。'
            : session.local_models
              ? '在左侧「模型设置」中选择服务商，填写 API 密钥和模型 ID，点击「启用模型」。配置仅保留到本机服务退出。'
              : '当前未启用远程模型。'}
        </p>
        <h3>03 · 检查并评审</h3>
        <p>
          核对变更、计划和引用。
          {session.verification_enabled
            ? '请以每个任务的验证记录为准。'
            : '当前未启用容器验证，静态检查不等于测试通过。'}
          {session.demo ? '可点击左下角切换演示身份。' : ''}
        </p>
        <h3>04 · 应用补丁</h3>
        <p>
          通过后可由任务发起人生成新快照，浏览代码、对比变更并查看快照关系。演示回放只适用于原始示例。
        </p>
        <p>下载补丁及对应源码。解压源码，在项目根目录检查后应用，最后自行运行完整测试。</p>
        <pre>git apply --check /path/to/update.patch{'\n'}git apply /path/to/update.patch</pre>
      </div>
    </Dialog>
  )
}
