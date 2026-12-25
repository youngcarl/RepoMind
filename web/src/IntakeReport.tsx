import { useMemo, useRef, useState } from 'react'
import { ChangeGate, IntakeChecks } from './ChangeGate'
import { DiffFile } from './Code'
import { parseDiff } from './diff'
import { producers, type RiskFlag, type IntakeReport } from './api'

export function IntakeEvidence({ data }: { data: IntakeReport }) {
  return (
    <details className="intake-evidence">
      <summary>核对摘要 · SHA-256</summary>
      <p>
        {data.raw_sha256 === data.patch_sha256
          ? '提交文本与规范补丁一致。'
          : '输入与规范补丁的字节不同，评审和导出以规范补丁为准。'}
      </p>
      <dl>
        {[
          ['基准快照', data.revision],
          ['候选快照', data.candidate_revision],
          ['门禁策略', data.gate.policy_digest],
          ['提交文本', data.raw_sha256],
          ['规范补丁', data.patch_sha256],
        ].map(([label, digest]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              <code dir="ltr">{digest}</code>
            </dd>
          </div>
        ))}
      </dl>
    </details>
  )
}

export function IntakeReportView({
  data,
  recorded = false,
}: {
  data: IntakeReport
  recorded?: boolean
}) {
  const files = useMemo(() => parseDiff(data.diff), [data.diff])
  const root = useRef<HTMLDivElement>(null)
  const [notice, setNotice] = useState('')
  function locate(flag: RiskFlag) {
    const index = files.findIndex((f) => f.path === flag.path)
    const panel = root.current?.querySelectorAll<HTMLDetailsElement>('details.diff')[index]
    if (!panel) return
    panel.open = true
    const row = flag.side ? files[index].rows.findIndex((r) => r[flag.side!] === flag.line) : -1
    const target = panel.querySelectorAll<HTMLElement>('.row')[row]
    const focus = target ?? panel.querySelector('summary')
    if (target) target.tabIndex = -1
    focus?.focus({ preventScroll: true })
    focus?.scrollIntoView?.({ block: 'center', inline: 'nearest' })
    setNotice(target ? '' : '该位置不在差异中或未标明原/新文件，已定位到对应文件。')
  }
  return (
    <section className="intake-report">
      <h3 role="status">
        {recorded ? '已核对送审记录' : data.submittable ? '可送审' : '暂不可送审'} · {data.paths.length}{' '}
        个文件
      </h3>
      <p className="hint">来源声明：{producers[data.producer]} · 未验证工具身份</p>
      <ChangeGate gate={data.gate} locate={locate} />
      <IntakeChecks checks={data.checks} />
      <IntakeEvidence data={data} />
      <h3>规范补丁</h3>
      {notice && (
        <p className="hint" role="status">
          {notice}
        </p>
      )}
      <div ref={root} className="intake-files">
        {files.map((file) => (
          <DiffFile key={file.path} file={file} />
        ))}
      </div>
    </section>
  )
}
