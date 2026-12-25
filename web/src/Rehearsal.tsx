import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Pin } from 'lucide-react'
import { useApi, type BudgetPlan, type RehearsalResult } from './api'
import type { CheckScope } from './CoverageCheck'
import { Busy } from './ui'
import './rehearsal.css'

const labels = {
  whole: '全文',
  window: '单文件截窗',
  trimmed: '总预算裁剪',
  budget: '预算不足',
  slots: '文件数上限',
}
const grades = { full: '完整覆盖', partial: '部分覆盖', none: '未覆盖' }
const n = (value: number) => Number.isSafeInteger(value) && value >= 0
const format = (value: number) => value.toLocaleString('zh-CN')
const full = (plan: BudgetPlan) => plan.targets.filter((t) => t.editing === 'full').length
const score = (plan: BudgetPlan) => [
  { fits: 2, depends: 1, over: 0 }[plan.payload.state],
  full(plan),
  plan.targets.filter((t) => t.editing === 'partial').length,
  plan.rows.filter((r) => r.state === 'whole' || r.state === 'window').length,
]

type Payload = BudgetPlan['payload']
const payloadLabels = { fits: '预算内', depends: '取决于计划', over: '必定超限' }
const jsonLength = (value: unknown) => Array.from(JSON.stringify(value)).length

function validPayload({ payload: p, rows, characters }: BudgetPlan, prompt: string) {
  if (!p || p.limit !== 48000 || ![p.source_json, p.edit_min, p.edit_max, p.repair_extra_max].every(n))
    return false
  const files = rows.filter((r) => r.state !== 'budget' && r.state !== 'slots')
  const frame = jsonLength(Object.fromEntries(files.map((r) => [r.path, ''])))
  const extra = files.length ? 36473 + 6 * Math.max(...files.map((r) => jsonLength(r.path) - 2)) : 0
  return (
    p.source_json >= frame + characters &&
    p.source_json <= frame + 6 * characters &&
    p.edit_min === 33 + jsonLength(prompt.trim()) + p.source_json &&
    p.edit_max === p.edit_min + 10814 &&
    p.repair_extra_max === extra &&
    p.state === (p.edit_min > p.limit ? 'over' : p.edit_max > p.limit ? 'depends' : 'fits')
  )
}

function PayloadMeter({ value: p }: { value: Payload }) {
  const over = p.state === 'over'
  const gap = over ? p.edit_min - p.limit : Math.abs(p.limit - p.edit_max)
  return (
    <section className={'payload-budget ' + p.state} aria-label="业务 JSON 预算" aria-live="polite">
      <div>
        <strong>业务 JSON · {payloadLabels[p.state]}</strong>
        <b>
          {over ? '至少超出' : p.state === 'fits' ? '至少剩余' : '最多超出'} {format(gap)} 字符
        </b>
      </div>
      <div>
        首次编辑 {format(p.edit_min)}–{format(p.edit_max)} / {format(p.limit)} 字符
      </div>
      <div>
        <span>源码 JSON {format(p.source_json)} 字符</span>
        <span>修正最多另增 {format(p.repair_extra_max)} 字符</span>
      </div>
      <p>
        {p.state === 'fits'
          ? '含源码、需求和计划，按最长计划估算仍在限额内。'
          : over
            ? '即使计划最短也会超限。'
            : '计划长度及转义会影响是否超限。'}
        {p.state !== 'fits' && '检查引号或换行密集的文件，排除非必要文件后重新预览。'}
        修正仍可能超限。字符数不等于 Token 或费用。
      </p>
    </section>
  )
}

export function budgetMatches(
  data: RehearsalResult,
  { scope, prompt, repo }: Pick<CheckScope, 'scope' | 'prompt' | 'repo'>,
) {
  const pins = scope.pinned_paths ?? []
  const candidates = [
    ...new Set(scope.evidence.map((e) => e.path).filter((p) => !pins.includes(p))),
  ].slice(0, 6)
  const ordered = [...pins, ...candidates]
  const allowed = new Map(
    repo.files.filter((f) => !scope.excluded_paths.includes(f.path)).map((f) => [f.path, f.lines]),
  )
  const { limits } = scope
  if (
    !data ||
    data.digest !== scope.digest ||
    repo.revision !== scope.revision ||
    !n(data.omitted) ||
    !n(data.unresolved) ||
    data.permutations !== candidates.reduce((a, _, i) => a * (i + 1), 1)
  )
    return false

  function valid(plan: BudgetPlan, base?: BudgetPlan) {
    if (
      !plan ||
      !n(plan.characters) ||
      plan.characters > limits.characters ||
      !Array.isArray(plan.rows) ||
      plan.rows.length !== ordered.length ||
      !Array.isArray(plan.targets) ||
      plan.targets.length + data.unresolved > 16 ||
      (base && base.targets.length !== plan.targets.length)
    )
      return false
    const remaining = new Set(ordered)
    let used = 0
    for (const [i, row] of plan.rows.entries()) {
      if (
        !row ||
        !remaining.delete(row.path) ||
        !allowed.has(row.path) ||
        ((!base || i < pins.length) && row.path !== ordered[i]) ||
        row.pinned !== pins.includes(row.path) ||
        ![row.start, row.end, row.chosen, row.source].every(n) ||
        row.chosen > row.source ||
        row.chosen > limits.per_file ||
        (base && base.rows.find((r) => r.path === row.path)?.source !== row.source) ||
        typeof row.state !== 'string' ||
        !Object.hasOwn(labels, row.state)
      )
        return false
      if (
        row.chosen === 0
          ? row.start !== 0 || row.end !== 0
          : !row.start || row.start > row.end || row.end > allowed.get(row.path)!
      )
        return false
      if (row.state === 'slots' || row.state === 'budget') {
        if (row.pinned || row.chosen !== 0) return false
      } else if ((row.state === 'whole') !== (row.source === row.chosen)) return false
      if (row.pinned) {
        const w = scope.pinned_windows?.find((w) => w.path === row.path)
        if (!w || row.chosen !== Array.from(w.text).length || w.start !== row.start || w.end !== row.end)
          return false
      }
      used += row.chosen
    }
    return (
      used === plan.characters &&
      validPayload(plan, prompt) &&
      plan.targets.every((t, i) => {
        const prior = base?.targets[i]
        return (
          t &&
          typeof t.mention === 'string' &&
          !!t.mention &&
          prompt.includes(t.mention) &&
          allowed.has(t.path) &&
          typeof t.planning === 'string' &&
          typeof t.editing === 'string' &&
          Object.hasOwn(grades, t.planning) &&
          Object.hasOwn(grades, t.editing) &&
          (!prior ||
            (prior.path === t.path && prior.mention === t.mention && prior.planning === t.planning))
        )
      })
    )
  }
  if (!valid(data.baseline)) return false
  if (data.alternative === null) return true
  if (!valid(data.alternative, data.baseline)) return false
  const a = score(data.alternative),
    b = score(data.baseline)
  const first = a.findIndex((x, i) => x !== b[i])
  return first >= 0 && a[first] > b[first]
}

function Result({ data, scope, disabled, pin }: CheckScope & { data: RehearsalResult }) {
  const [other, select] = useState(false)
  const current = other && data.alternative ? data.alternative : data.baseline
  const total = scope.limits.characters
  return (
    <section className="budget coverage-results" aria-label="编辑预算试算">
      <h3 role="status">试算 {data.permutations} 种排列</h3>
      <p>
        固定文件优先，再排列检索命中的前 6 个非固定文件。仅供试算，不代表模型实际选择，不改变任务顺序。
      </p>
      <div className="budget-pick">
        {[data.baseline, data.alternative].map(
          (p, i) =>
            p && (
              <button
                type="button"
                key={i}
                aria-pressed={other === !!i}
                aria-label={i ? '备选顺序' : '检索顺序'}
                onClick={() => select(!!i)}
              >
                <strong>{i ? '备选顺序' : '检索顺序'}</strong>
                <small>
                  完整覆盖 {full(p)}/{p.targets.length} · {payloadLabels[p.payload.state]}
                </small>
              </button>
            ),
        )}
      </div>
      <p>
        {data.alternative
          ? '先比较首次编辑 JSON 超限风险，再按完整覆盖、部分覆盖、未受总预算裁剪的窗口数排序。'
          : '未找到更优顺序。'}
      </p>
      <div className="budget-meter">
        <span>
          编辑窗口 · {current.rows.filter((r) => r.state !== 'slots' && r.state !== 'budget').length}/
          {scope.limits.files} 文件
        </span>
        <b>
          {format(current.characters)} / {format(total)} 字符
        </b>
      </div>
      <progress max={total} value={current.characters} aria-label="编辑字符预算" />
      <PayloadMeter value={current.payload} />
      <section aria-label="点名覆盖">
        <h4>点名覆盖</h4>
        {(data.unresolved > 0 || data.omitted > 0) && (
          <p>
            歧义或未匹配 {data.unresolved} 项 · 另有 {data.omitted} 项未纳入
          </p>
        )}
        {!current.targets.length ? (
          <p>未识别到唯一匹配的点名。</p>
        ) : (
          <div className="budget-targets">
            {current.targets.map((t, i) => (
              <div key={i}>
                <code>{t.mention}</code>
                {t.mention !== t.path && <small> · {t.path}</small>}
                <div className="coverage-grades">
                  <span>
                    规划 <b className={t.planning}>{grades[t.planning]}</b>
                  </span>
                  <span>
                    编辑 <b className={t.editing}>{grades[t.editing]}</b>
                  </span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
      <section aria-label="文件窗口">
        <h4>
          文件窗口 <small>入窗 / 文件字符数</small>
        </h4>
        {!current.rows.length ? (
          <p>未检索到候选文件。</p>
        ) : (
          <ol>
            {current.rows.map((row, i) => (
              <li key={row.path}>
                <div>
                  <code>
                    {i + 1}. {row.path}
                  </code>
                  <div>
                    <b className={row.state}>{labels[row.state]}</b> · {format(row.chosen)} /{' '}
                    {format(row.source)}
                    {row.start > 0 && ' · L' + row.start + '–' + row.end}
                  </div>
                </div>
                {row.pinned ? (
                  <strong>已固定</strong>
                ) : (
                  row.source > 0 &&
                  (scope.pinned_paths?.length ?? 0) < 2 && (
                    <button
                      type="button"
                      className="btn"
                      disabled={disabled}
                      aria-label={'固定试算文件 ' + row.path}
                      onClick={() => pin(row.path)}
                    >
                      <Pin size={12} />
                      固定
                    </button>
                  )
                )}
              </li>
            ))}
          </ol>
        )}
        <p>固定文件后需重新预览并授权，不保证实际修改。</p>
      </section>
    </section>
  )
}

export default function Rehearsal(props: CheckScope) {
  const api = useApi()
  const key = useId()
  const { scope, repo, prompt } = props
  const q = useQuery({
    queryKey: ['rehearsal', repo.id, scope.digest, key],
    queryFn: ({ signal }) =>
      api.rehearsal(
        {
          repo_id: repo.id,
          prompt,
          context_digest: scope.digest,
          excluded_paths: scope.excluded_paths,
          ...(scope.pinned_paths?.length && { pinned_paths: scope.pinned_paths }),
        },
        signal,
      ),
    gcTime: 0,
    retry: false,
    staleTime: Infinity,
    refetchOnReconnect: false,
  })
  if (q.isPending || q.isFetching) return <Busy label="正在试算编辑预算" />
  if (q.error || !budgetMatches(q.data, props))
    return (
      <p className="warning" role="alert">
        {q.error ? '暂时无法试算。' : '试算结果与当前预览不一致，未显示。'}{' '}
        <button type="button" className="link" disabled={props.disabled} onClick={() => q.refetch()}>
          重新试算
        </button>
      </p>
    )
  return <Result data={q.data} {...props} />
}
