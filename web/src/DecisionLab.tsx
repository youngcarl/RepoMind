import { useRef, useState, useEffect } from 'react'
import {
  ArrowRight,
  Check,
  ChevronRight,
  CircleCheck,
  CircleX,
  FlaskConical,
  GitCompareArrows,
  ListChecks,
  RotateCcw,
  ShieldCheck,
  Trophy,
  Undo2,
  X,
} from 'lucide-react'
import lab from './decision-lab.json'
import { createPortal } from 'react-dom'
import { parseDiff } from './diff'
import { DiffFile } from './Code'

type Exercise = (typeof lab.cases)[number]
type Choice = Exercise['choices'][number]
type Decision = 'approve' | 'reject'
const verdict = (value: string) => (value === 'approve' ? '放行' : '退回')
const stageNames: Record<string, string> = { planning: '规划', edit: '编辑', repair: '修正' }
const coverage: Record<string, string> = { full: '完整覆盖', partial: '部分覆盖', none: '未覆盖' }
const total = lab.cases.length

function Details({ entry, choice }: { entry: Exercise; choice: Choice }) {
  return (
    <div className="lab-details">
      <details>
        <summary>
          <ListChecks size={15} />
          运行轨迹
          <ChevronRight size={14} className="chevron" />
        </summary>
        <ol>
          {choice.stages.map((step) => (
            <li key={step.seq}>
              <b>
                {stageNames[step.stage]} #{step.seq}
              </b>
              <span>源码片段 {step.characters.toLocaleString('zh-CN')} 字符</span>
              {step.stage === 'edit' && choice.diagnostic && (
                <div className="lab-diagnostic">
                  <strong>语法诊断</strong>
                  <pre>首次编辑：{choice.rejected_edit}</pre>
                  <pre>{choice.diagnostic}</pre>
                </div>
              )}
            </li>
          ))}
          <li>
            <b>参考评审</b>
            <span>{verdict(choice.decision)}</span>
          </li>
        </ol>
        <p>
          补丁 SHA-256<code>{choice.patch_sha256}</code>
        </p>
      </details>
      <details>
        <summary>
          <GitCompareArrows size={15} />
          需求引用
          <ChevronRight size={14} className="chevron" />
        </summary>
        <div className="lab-reference">
          <code>{entry.target}</code>
          <code>{entry.symbol}</code>
          {choice.stages.map((step) => (
            <div key={step.seq} className="ev-tags">
              <span>
                {stageNames[step.stage]} #{step.seq}
              </span>
              <b className={step.coverage}>{coverage[step.coverage]}</b>
            </div>
          ))}
          <span>
            {choice.hunks.length
              ? '涉及区块 ' + choice.hunks.map((n) => '#' + n).join('、')
              : '未涉及变更'}
          </span>
          {choice.stages.some((step) => step.stage === 'planning' && step.coverage === 'none') && (
            <span>规划片段未覆盖该符号，编辑阶段仍可通过候选路径选取源码。</span>
          )}
          <small>只核对符号原文范围，覆盖不代表需求已完成。</small>
        </div>
      </details>
    </div>
  )
}

function TestResult({ name, count, failed }: { name: string; count: number; failed: number }) {
  const Icon = failed ? CircleX : CircleCheck
  return (
    <div className={failed ? 'lab-fail' : 'lab-pass'}>
      <Icon size={15} />
      <span>{name}</span>{' '}
      <b>
        {count - failed} / {count} 通过
      </b>
    </div>
  )
}

function Reveal({
  entry,
  alternate,
  answer,
}: {
  entry: Exercise
  alternate: boolean
  answer: Decision
}) {
  const choice = entry.choices[Number(alternate)]
  const correct = answer === entry.choices[0].decision
  const Icon = correct ? CircleCheck : CircleX
  return (
    <section aria-label="评审结果" className="lab-reveal">
      <div className={correct ? 'lab-pass' : 'lab-fail'} role="status">
        <Icon size={17} />
        <strong>
          候选补丁 · <span>{correct ? '判断正确' : '判断有误'}</span>
        </strong>
        <span>你的选择：{verdict(answer)}</span>
      </div>
      <div className="lab-tests">
        <h3>{alternate ? '对照补丁' : '候选补丁'} · 容器实测</h3>
        <TestResult name="可见测试" count={choice.visible} failed={choice.visible_failed} />
        <TestResult name="隐藏测试" count={choice.hidden} failed={choice.hidden_failed} />
        <strong>参考评审：{verdict(choice.decision)}</strong>
      </div>
      <div className="lab-lesson">
        <h3>边界反例</h3>
        <code>{entry.example}</code>
        <p>{entry.lesson}</p>
      </div>
      <Details key={choice.patch_sha256} entry={entry} choice={choice} />
    </section>
  )
}

export function DecisionLab({ slot }: { slot: HTMLDivElement | null }) {
  const [current, setCurrent] = useState(0)
  const [answers, setAnswers] = useState<Record<number, Decision>>({})
  const [alternate, setAlternate] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const entry = lab.cases[current]
  const answer = answers[current]
  const choice = entry.choices[Number(alternate)]
  const files = parseDiff(choice.patch)
  const count = Object.keys(answers).length
  const score = lab.cases.filter((item, i) => item.choices[0].decision === answers[i]).length
  const finished = count === total
  const name = alternate ? '对照补丁' : '候选补丁'
  function pick(index: number) {
    setCurrent(index)
    setAlternate(false)
    const dialog = root.current?.closest('dialog')
    if (dialog) dialog.scrollTop = 0
  }
  function next() {
    if (finished) {
      setAnswers({})
      pick(0)
      return
    }
    for (let offset = 1; offset <= total; offset++) {
      const index = (current + offset) % total
      if (!answers[index]) {
        pick(index)
        return
      }
    }
  }
  useEffect(() => {
    if (answer) root.current?.querySelector<HTMLElement>('.lab-verdict')?.focus({ preventScroll: true })
  }, [answer, current])
  return (
    <>
      {slot &&
        createPortal(
          <>
            <span>{finished ? '挑战完成' : '已答 ' + count}</span>
            <strong>
              <Trophy size={14} />
              答对 {score} / {total}
            </strong>
          </>,
          slot,
        )}
      <div className="decision-lab" ref={root}>
        <p className="lab-intro">
          <FlaskConical size={14} />
          固定回复的合成回放，不调用模型，不影响审批。关闭后重置本轮答题记录。
        </p>
        <nav aria-label="选择题目">
          {lab.cases.map((item, i) => {
            const done = answers[i]
            const ok = done === item.choices[0].decision
            const Status = ok ? Check : X
            return (
              <button
                type="button"
                key={item.slug}
                aria-label={'第 ' + (i + 1) + ' 题'}
                title={item.title}
                aria-pressed={current === i}
                onClick={() => pick(i)}
                className={done ? (ok ? 'correct' : 'incorrect') : ''}
              >
                <b>{done ? <Status size={13} /> : i + 1}</b>
                <span className="ellipsis">{item.title}</span>
              </button>
            )
          })}
        </nav>
        <div className="lab-body">
          <section className="lab-work">
            <div className="lab-task">
              <h3>
                <small>第 {current + 1} 题</small>
                {entry.title}
              </h3>
              <p>
                {entry.prompt
                  .split(String.fromCharCode(96))
                  .map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part))}
              </p>
            </div>
            <div className="lab-patches">
              {answer ? (
                <div role="group" aria-label="切换补丁">
                  <button aria-pressed={!alternate} onClick={() => setAlternate(false)}>
                    候选补丁
                  </button>
                  <button aria-pressed={alternate} onClick={() => setAlternate(true)}>
                    对照补丁
                  </button>
                </div>
              ) : (
                <h3>候选补丁</h3>
              )}
              <small>{files.length} 个文件</small>
            </div>
            <section aria-label={name} key={choice.patch_sha256} className="lab-diff">
              {files.length ? (
                files.map((file, i) => <DiffFile key={i} file={file} />)
              ) : (
                <pre>{choice.patch}</pre>
              )}
            </section>
          </section>
          {answer ? (
            <aside className="lab-verdict" tabIndex={-1}>
              <Reveal entry={entry} alternate={alternate} answer={answer} />
              <button className="btn primary lab-next" onClick={next}>
                {finished ? (
                  <>
                    <RotateCcw size={15} />
                    重新挑战
                  </>
                ) : (
                  <>
                    下一题
                    <ArrowRight size={16} />
                  </>
                )}
              </button>
            </aside>
          ) : (
            <aside className="lab-vote">
              <div className="lab-emblem">
                <ShieldCheck size={24} />
              </div>
              <h3>这份补丁可以放行吗？</h3>
              <p>对照需求检查实现和边界条件。选择后可查看容器测试记录、参考评审和另一份补丁。</p>
              <div>
                <button className="btn" onClick={() => setAnswers({ ...answers, [current]: 'reject' })}>
                  <Undo2 size={15} />
                  退回
                </button>
                <button className="btn" onClick={() => setAnswers({ ...answers, [current]: 'approve' })}>
                  <Check size={16} />
                  放行
                </button>
              </div>
              <small>每题记录首次判断，已答题目可回看。</small>
            </aside>
          )}
        </div>
      </div>
    </>
  )
}
