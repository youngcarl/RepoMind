import { useState } from 'react'
import { ShieldCheck, ShieldAlert, ShieldX } from 'lucide-react'
import type { IntakeReport, RiskFlag } from './api'
import './intake.css'

const labels = { pass: '未命中规则', review: '需人工核对', block: '命中阻断规则' }
const statuses = { passed: '通过', failed: '失败', skipped: '跳过' }
export function ChangeGate({
  gate,
  locate,
}: {
  gate: IntakeReport['gate']
  locate?: (f: RiskFlag) => void
}) {
  const [onlyBlock, setOnlyBlock] = useState(false)
  const verdict = gate.verdict
  const Icon = { pass: ShieldCheck, review: ShieldAlert, block: ShieldX }[verdict]
  const findings = onlyBlock ? gate.findings.filter((f) => f.severity === 'block') : gate.findings
  return (
    <section className={'gate-report ' + verdict} aria-label="变更风险">
      <header>
        <Icon size={17} />
        <strong>{labels[verdict]}</strong>
        <small>共 {gate.total} 项</small>
      </header>
      {!gate.total ? (
        <p>仅按已配置的差异规则检查，不代表业务正确或测试通过。</p>
      ) : (
        <>
          {gate.total > gate.findings.length && (
            <p className="gate-more">仅展示返回的 {gate.findings.length} 项，请拆分补丁核对其余风险。</p>
          )}
          {gate.findings.some((f) => f.severity === 'block') &&
            gate.findings.some((f) => f.severity === 'review') && (
              <button
                type="button"
                className="link"
                aria-pressed={onlyBlock}
                onClick={() => setOnlyBlock(!onlyBlock)}
              >
                {onlyBlock ? '显示全部风险' : '只看阻断项'}
              </button>
            )}
          <ol>
            {findings.map((flag, i) => {
              const location = (
                <>
                  <bdi>{flag.path}</bdi> ·{' '}
                  {flag.side === 'before' ? '原文件' : flag.side === 'after' ? '修改后' : ''}第{' '}
                  {flag.line} 行
                </>
              )
              return (
                <li key={i}>
                  <div>
                    <b className={flag.severity}>{flag.severity === 'block' ? '阻断' : '核对'}</b>
                    <code>{flag.code}</code>
                  </div>
                  <p>{flag.message}</p>
                  {locate ? (
                    <button className="link" type="button" onClick={() => locate(flag)}>
                      {location}
                    </button>
                  ) : (
                    <small>{location}</small>
                  )}
                </li>
              )
            })}
          </ol>
        </>
      )}
    </section>
  )
}
export function IntakeChecks({ checks }: { checks: IntakeReport['checks'] }) {
  return (
    <section aria-label="静态核对" className="intake-checks">
      {checks.map((c, i) => (
        <details key={i} open={c.status === 'failed'}>
          <summary>
            <span>{c.name}</span>
            <b className={c.status}>{statuses[c.status]}</b>
          </summary>
          <p>{c.detail}</p>
        </details>
      ))}
    </section>
  )
}
