import { createContext, useContext } from 'react'
import { consumeEvents } from './stream'

export type Auth = { demoReviewer?: true; key?: string }
export type Quota = {
  day: string
  reset_at: string
  limit: number | null
  used: number
  remaining: number | null
  exhausted: boolean
}
export type Session = {
  workspace: string
  actor: string
  role: 'developer' | 'reviewer'
  demo: boolean
  remote_enabled: boolean
  model: string | null
  verification_enabled: boolean
  local_models?: boolean
}

export type LocalProvider = 'openai' | 'deepseek' | 'openrouter'
export type ModelSettings = {
  enabled: boolean
  provider: LocalProvider
  model: string
  providers: { id: LocalProvider; label: string; base_url: string }[]
  revision: string
}
export type ModelAccess = {
  provider: LocalProvider
  revision: string
  api_key?: string
}
export type Repo = {
  id: string
  name: string
  revision: string
  created_at: string
  sample: boolean
  files: { path: string; lines: number; language: string }[]
  symbols: number
  edges: { source: string; target: string }[]
}
export type Derivation = {
  task_id: string
  base_id: string
  head_id: string
  base_name: string
  head_name: string
  base_revision: string
  head_revision: string
  patch_sha256: string
  created_by: string
  created_at: string
  changed_paths: string[]
}
export type GeneratedSnapshot = { derivation: Derivation; repo: Repo }
export type Snapshot = GeneratedSnapshot | { derivation: null; repo: null }
export type Lineage = {
  ancestors: Derivation[]
  children: Derivation[]
  ancestors_truncated: boolean
  children_truncated: boolean
}
export type Impact = {
  roots: string[]
  affected: { path: string; distance: number; chain: string[]; is_test: boolean }[]
  dependencies: { source: string; target: string }[]
  tests: string[]
  unsupported: string[]
}
export type Change = {
  kind: 'modified' | 'added' | 'deleted' | 'renamed'
  path: string
  old_path: string | null
  old_lines: number
  new_lines: number
}
export type Comparison = {
  base: Pick<Repo, 'id' | 'name' | 'revision'>
  head: Pick<Repo, 'id' | 'name' | 'revision'>
  counts: Record<Change['kind'] | 'unchanged', number>
  changes: Change[]
  before: Impact | null
  after: Impact | null
  tests: string[]
}
export type DependencyDelta = {
  edge_count: number
  edges: Repo['edges']
  pair_count: number
  group_count: number
  cycles: { loop: string[]; size: number; pairs: number }[]
}
export type CallStatus =
  'incompatible' | 'async_changed' | 'removed' | 'compatible' | 'unknown' | 'baseline_invalid'
export type CallSignature = { line: number; signature: string }
export type CallImpact = Omit<ProposalDelta, 'added' | 'removed'> & {
  unparsed: string[]
  omitted: number
  items: {
    path: string
    name: string
    before: CallSignature
    after: CallSignature | null
    calls: { path: string; line: number; status: CallStatus }[]
    omitted: number
  }[]
}
export type TestLocation = { start: number; end: number; assertions: number }
export type TestAudit = Omit<ProposalDelta, 'added' | 'removed'> & {
  unparsed: string[]
  omitted: number
  items: {
    path: string
    name: string
    before: TestLocation | null
    after: TestLocation | null
    signals: string[]
  }[]
}
export type ProposalDelta = {
  task_id: string
  repo_id: string
  revision: string
  patch_sha256: string
  candidate_revision: string
  changed: string[]
  added: DependencyDelta
  removed: DependencyDelta
}
export type DependencyChanges = Pick<Comparison, 'base' | 'head'> & {
  renamed: number
  added: DependencyDelta
  removed: DependencyDelta
}
export type FileDiff = { diff: string; omitted: boolean; reason: string | null }

export type Ref = { path: string; start: number; end: number; symbol: string; snippet: string }
export type RetrievalMode = 'full' | 'lexical' | 'body' | 'identifier'
export type IdentifierAlignment = {
  query: string
  target: string
  field: 'symbol' | 'path'
  rule: 'compact' | 'initials' | 'typo' | 'suffix'
  contribution: number
}
export type MatchField = 'body' | 'symbol' | 'path'
export type Explained = Ref & {
  rank: number
  raw_rank: number
  score: number
  direct: number
  graph: number
  identifier?: number
  alignment?: IdentifierAlignment | null
  exact: boolean
  multiplier: number
  kinds: MatchField[]
  terms: { term: string; fields: MatchField[]; contribution: number; expanded: boolean }[]
  omitted: number
  omitted_contribution: number
  via: { path: string; direction: 'imports' | 'imported_by' } | null
}
export type SearchDiagnostics = {
  mode: RetrievalMode
  candidates: number
  matched: number
  terms: string[]
  results: Explained[]
}
export type PinnedWindow = {
  path: string
  start: number
  end: number
  text: string
  truncated: boolean
  // Optional paired metadata: half-open Unicode offsets and inclusive 1-based lines.
  parts?: [number, number][]
  line_ranges?: [number, number][]
}
export type ContextPreview = {
  digest: string
  revision: string
  model: string
  provider: string
  file_count: number
  excluded_paths: string[]
  pinned_paths?: string[]
  pinned_windows?: PinnedWindow[]
  inventory: string[]
  candidate_tests: string[]
  import_edges: string[][]
  evidence: Ref[]
  limits: { files: number; characters: number; per_file: number }
}
export type PreviewInput = {
  repo_id: string
  prompt: string
  excluded_paths: string[]
  pinned_paths?: string[]
}
export type CoverageCandidate = {
  path: string
  symbol: string | null
  start: number
  end: number
  planning: Coverage
  reserved: Coverage
  pinned: boolean
  can_pin: boolean
}
export type MentionCoverage = {
  mention: string
  kind: 'path' | 'symbol'
  state: 'missing' | 'ambiguous' | 'unique'
  total: number
  candidates: CoverageCandidate[]
}
export type BudgetRow = {
  path: string
  pinned: boolean
  source: number
  chosen: number
  start: number
  end: number
  state: 'whole' | 'window' | 'trimmed' | 'budget' | 'slots'
}
export type BudgetPlan = {
  payload: {
    limit: 48000
    source_json: number
    edit_min: number
    edit_max: number
    repair_extra_max: number
    state: 'fits' | 'depends' | 'over'
  }
  characters: number
  rows: BudgetRow[]
  targets: { mention: string; path: string; planning: Coverage; editing: Coverage }[]
}
export type RehearsalResult = {
  digest: string
  permutations: number
  omitted: number
  unresolved: number
  baseline: BudgetPlan
  alternative: BudgetPlan | null
}
export type ContextCoverage = { digest: string; omitted: number; items: MentionCoverage[] }
export type SubmitTask =
  | { repo_id: string; prompt: string; mode: 'demo' }
  | (PreviewInput & { mode: 'remote'; context_digest: string; confirm_remote: true })

export type Anchor = { path: string; side: 'old' | 'new'; line: number }
export type Thread = Anchor & {
  id: string
  messages: { actor: string; role: Session['role']; at: string; body: string }[]
  resolved_at: string | null
  resolved_by: string | null
}
export type ThreadSet = { patch_sha256: string; revision: number; threads: Thread[] }
export type ThreadAction =
  | { action: 'create'; anchor: Anchor; body: string }
  | { action: 'reply'; id: string; body: string }
  | { action: 'resolve'; id: string }
export type Check = { name: string; status: 'passed' | 'failed' | 'skipped'; detail: string }
export type AttemptReceipt = {
  task_id: string
  repo_id: string
  revision: string
  context_digest: string | null
  status: 'recorded' | 'none' | 'unavailable'
  attempts: { seq: number; stage: 'planning' | 'edit' | 'repair'; spans: EvidenceSpan[] }[]
}
export type EvidenceSpan = {
  path: string
  start: number
  end: number
  start_column: number
  end_column: number
  characters: number
  sha256: string
  pinned: boolean
}
export type Coverage = 'full' | 'partial' | 'none'
export type EvidenceHunk = {
  path: string
  index: number
  base_start: number
  base_lines: number
  result_start: number
  result_lines: number
  removed: number
  added: number
  edit_coverage: Coverage
  retrieval_coverage: Coverage
  insert_only: boolean
}
export type ChangeEvidence = {
  task_id: string
  revision: string
  patch_sha256: string
  mode: Task['mode']
  status: 'recorded' | 'replay' | 'unavailable'
  attempts: number
  windows: EvidenceSpan[]
  retrieval: EvidenceSpan[]
  hunks: EvidenceHunk[]
  reason: string | null
}
export type ReferenceCandidate = Pick<
  CoverageCandidate,
  'path' | 'symbol' | 'start' | 'end' | 'pinned'
> & {
  coverage: Coverage[]
  hunks: number[]
}
export type TaskReferences = Pick<
  ChangeEvidence,
  'task_id' | 'mode' | 'revision' | 'patch_sha256' | 'status' | 'reason'
> & {
  stages: { stage: 'planning' | 'edit' | 'repair'; seq: number }[]
  omitted: number
  items: (Omit<MentionCoverage, 'candidates'> & { candidates: ReferenceCandidate[] })[]
}
export type TransplantInput = {
  target_id: string
  target_revision: string
  base_revision: string
  patch_sha256: string
}
export type TransplantResult = TransplantInput & {
  result_revision: string | null
  status: 'ready' | 'already_applied' | 'conflict' | 'blocked'
  files: {
    path: string
    status: 'exact' | 'relocated' | 'already_applied' | 'conflict' | 'missing'
    hunks: {
      base_line: number
      target_line: number | null
      status: 'exact' | 'relocated' | 'already_applied' | 'missing' | 'ambiguous' | 'overlap' | 'changed'
      before_lines: number
      after_lines: number
    }[]
  }[]
  checks: Check[]
  diff: string
  reason: string | null
}
export type RevisionDiff = {
  parent_id: string
  child_id: string
  revision: string
  prior_sha256: string
  current_sha256: string
  paths: { path: string; status: 'retained' | 'added' | 'dropped' | 'modified' }[]
  diff: string
  omitted: boolean
}
export type Task = {
  id: string
  repo_id: string
  prompt: string
  status: 'queued' | 'running' | 'pending_review' | 'approved' | 'rejected' | 'failed' | 'cancelled'
  context_digest?: string | null
  retry_of?: string | null
  retry_id?: string | null
  revision_of?: string | null
  revision_id?: string | null
  rejection_digest?: string | null
  diagnosis?: {
    code: string
    title: string
    action: string
    stage?: 'planning' | 'edit' | 'repair'
    budget?: {
      characters: number
      limit: number
      over_by: number
      source_json: number
      repair_extra: number
    } | null
  } | null
  mode: 'demo' | 'remote' | 'external'
  created_at: string
  updated_at: string
  requested_by: string
  summary: string
  plan: string[]
  refs: Ref[]
  diff: string
  checks: Check[]
  error: string | null
  review: {
    decision: 'approve' | 'reject'
    comment: string
    actor: string
    at: string
    handoff_version?: number
    thread_revision?: number
    thread_digest?: string
    intake_digest?: string
    patch_sha256?: string
    base_revision?: string
  } | null
  usage: { input_tokens: number; output_tokens: number; calls: number; reported_calls?: number }
  model: string | null
}
export const producers = {
  other: '其他工具 / 手动编写',
  cursor: 'Cursor',
  'claude-code': 'Claude Code',
  codex: 'Codex',
} as const
export type IntakeInput = {
  repo_id: string
  revision: string
  producer: keyof typeof producers
  prompt: string
  patch: string
}
export type RiskFlag = {
  code: string
  severity: 'review' | 'block'
  side?: 'before' | 'after'
  path: string
  line: number
  message: string
}
export type IntakeReport = Pick<IntakeInput, 'repo_id' | 'revision' | 'producer'> & {
  patch_sha256: string
  raw_sha256: string
  candidate_revision: string
  diff: string
  paths: string[]
  checks: Check[]
  gate: {
    schema: 'repomind.gate/v1'
    omitted: number
    base_revision: string
    result_revision: string
    policy_digest: string
    changed: string[]
    patch_sha256: string
    executed_tests: false
    verdict: 'pass' | 'review' | 'block'
    findings: RiskFlag[]
    total: number
  }
  submittable: boolean
}
export type IntakePreview = IntakeReport & { ticket: string }
export type IntakeReceipt = IntakeReport & { task_id: string }

export type InboxKind = 'review' | 'resolve' | 'reply' | 'revise'
export type InboxFilter = { kind: InboxKind | 'all'; repo_id?: string; cursor?: string }
export type InboxItem = {
  task_id: string
  repo_id: string
  repo_name: string
  requested_by: string
  created_at: string
  updated_at: string
  mode: Task['mode']
  kind: InboxKind
  thread_id: string | null
  reply_count: number
  resolve_count: number
}
export type InboxPage = {
  counts: Record<InboxKind, number>
  items: InboxItem[]
  next_cursor: string | null
}
export type InsightsFilter = { days: 1 | 7 | 30; mode: Task['mode']; repo_id?: string }
export type Stage = 'queue' | 'execution' | 'model' | 'verification' | 'review'
export type Insights = {
  mode: Task['mode']
  days: InsightsFilter['days']
  window_start: string
  window_end: string
  scope: 'workspace' | 'repository'
  truncated: boolean
  limit: number
  total: number
  statuses: Record<Task['status'], number>
  retries: number
  repairs: number
  recovered: number
  usage: Task['usage'] & { reported_calls: number }
  latency: Record<Stage, { count: number; p50_ms: number | null; p95_ms: number | null }>
  trend: { start: string; total: number; failed: number; ready: number }[]
  diagnoses: { code: string; title: string; count: number }[]
  failures: { task_id: string; repo_id: string; created_at: string; code: string; title: string }[]
}
export type TaskEvent = { seq: number; kind: string; message: string; at: string; paths: string[] }

export const example = '为订单结算添加满 200 元减 20 元的优惠规则，退款订单不参与优惠，并补充边界测试。'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export function requestKey() {
  return (
    crypto.randomUUID?.() ??
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, '0'),
    ).join('')
  )
}

export function createApi(auth: Auth, expire: () => void) {
  // A retry represents one successor per task. Keep its key across an uncertain
  // response, even if the user closes the dialog or visits a different task.
  // The map is discarded with this identity, and is never persisted.
  const retryKeys = new Map<string, string>()
  async function request(path: string, opts: RequestInit = {}) {
    const headers = new Headers(opts.headers)
    if (auth.key) headers.set('Authorization', 'Bearer ' + auth.key)
    else if (auth.demoReviewer) headers.set('X-Demo-Role', 'reviewer')
    let response: Response
    try {
      response = await fetch('/api' + path, { ...opts, headers, redirect: 'error', cache: 'no-store' })
    } catch (error) {
      if (opts.signal?.aborted) throw error
      throw new ApiError(0, '连接失败，请确认服务可用后重试。')
    }
    if (!response.ok) {
      if (response.status === 401 && path != '/session') expire()
      const data = await response.json().catch(() => null)
      const detail = data?.detail
      const message =
        typeof detail === 'string'
          ? detail
          : Array.isArray(detail)
            ? detail.map((x) => x.msg).join('；')
            : '请求未完成 (' + response.status + ')，请稍后重试。'
      throw new ApiError(response.status, message.slice(0, 500))
    }
    return response
  }
  async function json<T>(path: string, opts?: RequestInit): Promise<T> {
    const response = await request(path, opts)
    if (!response.headers.get('content-type')?.includes('json'))
      throw new ApiError(0, '服务未返回有效数据，请检查 API 配置。')
    return response.json()
  }
  // Keep keys in same-origin POST bodies only. Never place them in query or mutation caches.
  function localModel<T>(action: string, input: object, signal: AbortSignal) {
    return json<T>('/local-model/' + action, {
      method: 'POST',
      mode: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-RepoMind-Local': '1' },
      body: JSON.stringify(input),
      signal,
    })
  }
  const enc = encodeURIComponent
  const pair = (base: string, head: string) => '?base=' + enc(base) + '&head=' + enc(head)
  function insightParams({ days, mode, repo_id }: InsightsFilter) {
    const params = new URLSearchParams({ days: String(days), mode })
    if (repo_id) params.set('repo_id', repo_id)
    return '?' + params.toString()
  }
  async function saveFile(url: string, filename: string, format: 'binary' | 'report' = 'binary') {
    const response = await request(url)
    const isHtml =
      response.headers.get('content-type')?.split(';')[0].trim().toLowerCase() === 'text/html'
    if (isHtml !== (format === 'report')) throw new ApiError(0, '文件响应异常，请稍后再试。')
    const objectUrl = URL.createObjectURL(await response.blob())
    const anchor = document.createElement('a')
    anchor.download = filename
    anchor.href = objectUrl
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(objectUrl), 30000)
  }
  return {
    session: (signal: AbortSignal) => json<Session>('/session', { signal }),
    modelSettings: (signal: AbortSignal) =>
      json<ModelSettings>('/local-model', { signal, mode: 'same-origin' }),
    listModels: (input: ModelAccess, signal: AbortSignal) =>
      localModel<{ models: string[] }>('models', input, signal),
    testModel: (input: ModelAccess & { model: string }, signal: AbortSignal) =>
      localModel<{ ok: true }>('test', input, signal),
    enableModel: (input: ModelAccess & { model: string }, signal: AbortSignal) =>
      localModel<ModelSettings>('enable', input, signal),
    clearModel: (revision: string, signal: AbortSignal) =>
      localModel<ModelSettings>('clear', { revision }, signal),
    quota: (signal: AbortSignal) => json<Quota>('/quota', { signal }),
    repos: (signal: AbortSignal) => json<Repo[]>('/repos', { signal }),
    repo: (id: string, signal: AbortSignal) => json<Repo>('/repos/' + enc(id), { signal }),
    tasks: (signal: AbortSignal) => json<Task[]>('/tasks', { signal }),
    task: (id: string, signal: AbortSignal) => json<Task>('/tasks/' + enc(id), { signal }),
    async stream(id: string, after: number, signal: AbortSignal, emit: (item: TaskEvent) => void) {
      const response = await request('/tasks/' + enc(id) + '/stream?after=' + after, {
        signal,
        headers: { Accept: 'text/event-stream' },
      })
      await consumeEvents(response, after, emit)
    },
    references: (id: string, signal: AbortSignal) =>
      json<TaskReferences>('/tasks/' + enc(id) + '/references', { signal }),
    attempts: (id: string, signal: AbortSignal) =>
      json<AttemptReceipt>('/tasks/' + enc(id) + '/attempts', { signal }),
    evidence: (id: string, signal: AbortSignal) =>
      json<ChangeEvidence>('/tasks/' + enc(id) + '/evidence', { signal }),
    callImpact: (id: string, signal: AbortSignal) =>
      json<CallImpact>('/tasks/' + enc(id) + '/call-impact', { signal }),
    testChanges: (id: string, signal: AbortSignal) =>
      json<TestAudit>('/tasks/' + enc(id) + '/test-changes', { signal }),
    proposalDependencies: (id: string, signal: AbortSignal) =>
      json<ProposalDelta>('/tasks/' + enc(id) + '/dependencies', { signal }),
    taskImpact: (id: string, signal: AbortSignal) =>
      json<Impact>('/tasks/' + enc(id) + '/impact', { signal }),
    fileImpact: (repo: string, path: string, signal: AbortSignal) =>
      json<Impact>('/repos/' + enc(repo) + '/impact?path=' + enc(path), { signal }),
    source: (repo: string, path: string, signal: AbortSignal) =>
      json<{ path: string; content: string }>('/repos/' + enc(repo) + '/source?path=' + enc(path), {
        signal,
      }),
    search: (repo: string, q: string, signal: AbortSignal) =>
      json<Ref[]>('/repos/' + enc(repo) + '/search?q=' + enc(q), { signal }),
    diagnose: (repo: string, query: string, mode: RetrievalMode, signal: AbortSignal) =>
      json<SearchDiagnostics>('/repos/' + enc(repo) + '/search/diagnose', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, mode }),
        signal,
      }),
    events: (id: string, signal: AbortSignal) =>
      json<TaskEvent[]>('/tasks/' + enc(id) + '/events', { signal }),
    upload: (body: FormData) => json<Repo>('/repos', { method: 'POST', body }),
    preview: (input: PreviewInput, signal: AbortSignal) =>
      json<ContextPreview>('/context/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
        signal,
      }),
    rehearsal: (input: PreviewInput & { context_digest: string }, signal: AbortSignal) =>
      json<RehearsalResult>('/context/rehearsal', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
        signal,
      }),
    coverage: (input: PreviewInput & { context_digest: string }, signal: AbortSignal) =>
      json<ContextCoverage>('/context/coverage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
        signal,
      }),
    taskContext: (id: string, signal: AbortSignal) =>
      json<ContextPreview>('/tasks/' + enc(id) + '/context', { signal }),
    previewIntake: (input: IntakeInput, signal: AbortSignal) =>
      json<IntakePreview>('/intake/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
        signal,
      }),
    submitIntake: (input: IntakeInput, ticket: string, key: string) =>
      json<Task>('/intake', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
        body: JSON.stringify({ ...input, ticket }),
      }),
    currentGate: (id: string, signal: AbortSignal) =>
      json<IntakeReport['gate']>('/tasks/' + enc(id) + '/gate', { signal }),
    intakeReceipt: (id: string, signal: AbortSignal) =>
      json<IntakeReceipt>('/tasks/' + enc(id) + '/intake', { signal }),
    create: (input: SubmitTask, key: string) =>
      json<Task>('/tasks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
        body: JSON.stringify(input),
      }),
    revise: (
      id: string,
      input: Extract<SubmitTask, { mode: 'remote' }>,
      rejection_digest: string,
      key: string,
    ) =>
      json<Task>('/tasks/' + enc(id) + '/revise', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
        body: JSON.stringify({ ...input, rejection_digest }),
      }),
    revisionDiff: (id: string, signal: AbortSignal) =>
      json<RevisionDiff>('/tasks/' + enc(id) + '/revision/diff', { signal }),
    cancelTask: (id: string, reason: string) =>
      json<Task>('/tasks/' + enc(id) + '/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason }),
      }),
    async retryTask(id: string, confirm_remote: boolean) {
      const key = retryKeys.get(id) ?? requestKey()
      retryKeys.set(id, key)
      const successor = await json<Task>('/tasks/' + enc(id) + '/retry', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': key },
        body: JSON.stringify({ confirm_remote }),
      })
      retryKeys.delete(id)
      return successor
    },
    threads: (id: string, signal: AbortSignal) =>
      json<ThreadSet>('/tasks/' + enc(id) + '/threads', { signal }),
    updateThreads: (id: string, { patch_sha256, revision }: ThreadSet, change: ThreadAction) => {
      const route =
        '/tasks/' +
        enc(id) +
        '/threads' +
        (change.action === 'create' ? '' : '/' + enc(change.id) + '/' + change.action)
      const body = JSON.stringify({
        patch_sha256,
        revision,
        ...(change.action === 'create' && change.anchor),
        ...(change.action !== 'resolve' && { body: change.body }),
      })
      return json<ThreadSet>(route, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      })
    },
    review: (id: string, decision: 'approve' | 'reject', comment: string, snapshot?: ThreadSet) =>
      json<Task>('/tasks/' + enc(id) + '/review', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          decision,
          comment,
          ...(decision === 'approve' &&
            snapshot && {
              patch_sha256: snapshot.patch_sha256,
              thread_revision: snapshot.threads.length ? snapshot.revision : undefined,
            }),
        }),
      }),
    transplant: (task: string, input: TransplantInput, signal: AbortSignal) =>
      json<TransplantResult>('/tasks/' + enc(task) + '/transplant/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(input),
        signal,
      }),
    snapshot: (task: string, signal: AbortSignal) =>
      json<Snapshot>('/tasks/' + enc(task) + '/snapshot', { signal }),
    derive: (task: string, base_revision: string, patch_sha256: string) =>
      json<GeneratedSnapshot>('/tasks/' + enc(task) + '/snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ base_revision, patch_sha256 }),
      }),
    lineage: (repo: string, signal: AbortSignal) =>
      json<Lineage>('/repos/' + enc(repo) + '/lineage', { signal }),
    compare: (base: string, head: string, signal: AbortSignal) =>
      json<Comparison>('/compare' + pair(base, head), { signal }),
    compareDependencies: (base: string, head: string, signal: AbortSignal) =>
      json<DependencyChanges>('/compare/dependencies' + pair(base, head), { signal }),
    compareDiff: (base: string, head: string, path: string, signal: AbortSignal) =>
      json<FileDiff>('/compare/diff' + pair(base, head) + '&path=' + enc(path), { signal }),
    inbox: ({ kind, repo_id, cursor }: InboxFilter, signal: AbortSignal) => {
      const params = new URLSearchParams({ kind, limit: '10' })
      if (repo_id) params.set('repo_id', repo_id)
      if (cursor) params.set('cursor', cursor)
      return json<InboxPage>('/inbox?' + params.toString(), { signal })
    },
    insights: (filter: InsightsFilter, signal: AbortSignal) =>
      json<Insights>('/insights' + insightParams(filter), { signal }),
    exportInsights: (filter: InsightsFilter) =>
      saveFile(
        '/insights/report' + insightParams(filter),
        'repomind-insights-' + filter.mode + '-' + filter.days + 'd.html',
        'report',
      ),
    compareReport: (base: string, head: string) =>
      saveFile(
        '/compare/report' + pair(base, head),
        'comparison-' + base.slice(0, 8) + '-' + head.slice(0, 8) + '.zip',
      ),
    exampleRepo: (id: string) =>
      json<Repo>('/repos/' + enc(id) + '/example', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      }),
    async download(id: string, kind: 'archive' | 'patch' | 'handoff') {
      const url = (kind === 'archive' ? '/repos/' : '/tasks/') + enc(id) + '/' + kind
      return saveFile(
        url,
        'repomind-' + id + { archive: '-snapshot.zip', patch: '.patch', handoff: '-handoff.zip' }[kind],
      )
    },
  }
}

export const ApiContext = createContext<ReturnType<typeof createApi> | null>(null)
export function useApi() {
  const api = useContext(ApiContext)
  if (!api) throw new Error('Missing API context')
  return api
}
