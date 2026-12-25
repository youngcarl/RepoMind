import { AlertTriangle, ArrowUpRight, ChevronRight, FileDiff, FlaskConical } from 'lucide-react'
import type { TestAudit, TestLocation, Repo } from './api'
import type { Patch } from './diff'
import './test-changes.css'

const labels: Record<string, string> = {
  removed: '测试移除',
  fewer_assertions: '断言减少',
  skip_added: '新增跳过',
  trivial_added: '新增恒真断言或同值比较',
  unreachable_added: '直接返回后新增断言',
  empty_added: '新用例未识别到断言',
  ambiguous: '同名重复定义',
}
const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const valid = (s: TestLocation | null, max: number) =>
  s === null ||
  (!!s &&
    count(s.start) &&
    count(s.end) &&
    s.start > 0 &&
    s.end >= s.start &&
    s.end <= max &&
    count(s.assertions))
export function validTestChanges(data: TestAudit, repo: Repo, patches: Patch[]) {
  if (
    !count(data.omitted) ||
    !Array.isArray(data.unparsed) ||
    !Array.isArray(data.items) ||
    data.items.length > 80 ||
    new Set(data.unparsed).size !== data.unparsed.length ||
    !data.unparsed.every((p) => data.changed.includes(p))
  )
    return false
  const files = new Map(repo.files.map((f) => [f.path, f.lines]))
  const changed = new Map(patches.map((f) => [f.path, f.added - f.deleted]))
  const seen = new Set<string>()
  return data.items.every((item) => {
    if (
      !item ||
      typeof item.name !== 'string' ||
      !item.name.trim() ||
      /[\x00-\x1f\x7f]/.test(item.name) ||
      data.unparsed.includes(item.path) ||
      !changed.has(item.path) ||
      !files.has(item.path) ||
      (!item.before && !item.after) ||
      !Array.isArray(item.signals) ||
      new Set(item.signals).size !== item.signals.length ||
      !item.signals.every((s) => typeof s === 'string' && Object.hasOwn(labels, s))
    )
      return false
    const key = JSON.stringify([item.path, item.name])
    if (seen.has(key)) return false
    seen.add(key)
    const lines = files.get(item.path)!
    return valid(item.before, lines) && valid(item.after, lines + changed.get(item.path)!)
  })
}

function Location({ label, loc }: { label: string; loc: TestLocation | null }) {
  return (
    <div>
      <span>{label}</span>
      {loc ? (
        <>
          <code>
            L{loc.start}
            {loc.start !== loc.end && '–' + loc.end}
          </code>
          <b>{loc.assertions} 个断言</b>
        </>
      ) : (
        <span>无此定义</span>
      )}
    </div>
  )
}

type Props = {
  data: TestAudit
  openDiff: (path: string) => void
  openSource: (path: string, start: number, end: number) => void
}
export function TestChanges({ data, openDiff, openSource }: Props) {
  const risk = data.items.filter((x) => x.signals.length > 0)
  const neutral = data.items.filter((x) => !x.signals.length)
  function group(title: string, items: TestAudit['items'], flagged: boolean) {
    const Icon = flagged ? AlertTriangle : FlaskConical
    return (
      <section aria-label={title} className={flagged ? 'test-risk' : 'test-other'}>
        <h3>
          <Icon size={16} />
          {title}
          <small>{items.length}</small>
        </h3>
        {!items.length && (
          <p>{flagged ? '已展示的测试变更中未识别到风险信号。' : '没有其他已展示的测试变更。'}</p>
        )}
        {items.map(({ path, name, before, after, signals }) => {
          const id = path + ' ' + name
          return (
            <article key={id} aria-label={id}>
              <header>
                <code>{name}</code>
                <small>{!before ? '新增' : !after ? '移除' : '修改'}</small>
              </header>
              <code>{path}</code>
              {!!signals.length && (
                <div className="test-signals">
                  {signals.map((s) => (
                    <span key={s}>{labels[s]}</span>
                  ))}
                </div>
              )}
              {signals.includes('ambiguous') && (
                <p>同名定义无法逐一匹配；各侧显示整体行段与断言总数。</p>
              )}
              <div className="test-locations">
                <Location label="基准" loc={before} />
                <Location label="提案" loc={after} />
              </div>
              <div className="test-links">
                <button
                  type="button"
                  className="link"
                  aria-label={'查看提案变更 ' + id}
                  onClick={() => openDiff(path)}
                >
                  <FileDiff size={14} />
                  查看提案变更
                </button>
                {before && (
                  <button
                    type="button"
                    className="link"
                    aria-label={'基准源码 ' + id}
                    onClick={() => openSource(path, before.start, before.end)}
                  >
                    基准源码
                    <ArrowUpRight size={13} />
                  </button>
                )}
              </div>
            </article>
          )
        })}
      </section>
    )
  }
  return (
    <div className="test-audit">
      <section aria-label="审查摘要" className="test-overview">
        <AdvisoryCounts
          entries={[
            ['需要关注', risk.length],
            ['其他变更', neutral.length],
            ['未解析', data.unparsed.length],
            ['省略', data.omitted],
          ]}
        />
        <p>
          仅静态比较已变更的 Python 测试函数。信号供人工复核，不代表测试已执行或通过，也不改变评审结论。
        </p>
        {data.omitted > 0 && <p>最多展示 80 项，含信号的变更优先。另有 {data.omitted} 项未展示。</p>}
        <ProposalHashes data={data} />
        {!!data.unparsed.length && (
          <div className="test-unparsed">
            <b>{data.unparsed.length} 个文件未能解析，请直接复核差异。</b>
            {data.unparsed.map((path) => (
              <button
                className="link"
                key={path}
                aria-label={'查看提案变更 ' + path}
                onClick={() => openDiff(path)}
              >
                <FileDiff size={14} />
                <code>{path}</code>
              </button>
            ))}
          </div>
        )}
        {!data.items.length && <p>没有可展示的测试函数变更。</p>}
      </section>
      {group('需要关注', risk, true)}
      {group('其他变更', neutral, false)}
    </div>
  )
}

export function ProposalHashes({
  data,
}: {
  data: Pick<TestAudit, 'revision' | 'candidate_revision' | 'patch_sha256'>
}) {
  return (
    <details>
      <summary>
        <ChevronRight size={14} className="chevron" />
        版本与补丁摘要
      </summary>
      <p>
        基准版本 <code>{data.revision}</code>
      </p>
      <p>
        候选版本 <code>{data.candidate_revision}</code>
      </p>
      <p>
        补丁 SHA-256 <code>{data.patch_sha256}</code>
      </p>
    </details>
  )
}
export function AdvisoryCounts({ entries }: { entries: [string, number][] }) {
  return (
    <dl>
      {entries.map(([term, n]) => (
        <div key={term}>
          <dt>{term}</dt>
          <dd>{n}</dd>
        </div>
      ))}
    </dl>
  )
}
