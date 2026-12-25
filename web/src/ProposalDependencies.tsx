import { lazy, useRef, useEffect, useState } from 'react'
import { GitFork, FlaskConical, Braces } from 'lucide-react'
import type { Task, Repo } from './api'
import type { Patch } from './diff'
import { Dialog } from './ui'
import { Feature } from './Feature'
const Report = lazy(() => import('./ProposalReport'))
type Props = {
  task: Task
  repo: Repo
  patches: Patch[]
  patch?: string
  openSource: (path: string, start?: number, end?: number) => void
}

export function ProposalDependencies(props: Props) {
  return (
    <>
      <Launch {...props} title="提案依赖" />
      <Launch {...props} title="测试变更审查" />
      <Launch {...props} title="调用兼容性" />
    </>
  )
}
export type LaunchProps = Props & { title: '提案依赖' | '测试变更审查' | '调用兼容性' }
function Launch(props: LaunchProps) {
  const [visible, show] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const target = useRef<string | null>(null)
  // Wait for the modal to release focus, then reopen even a collapsed patch.
  useEffect(() => {
    if (visible || !target.current) return
    const files = trigger.current
      ?.closest('.tab-body')
      ?.querySelectorAll<HTMLDetailsElement>('details.diff')
    const details = files?.item(props.patches.findIndex((p) => p.path === target.current))
    target.current = null
    if (details) {
      details.open = true
      details.querySelector('summary')?.focus({ preventScroll: true })
      details.scrollIntoView({ block: 'start' })
    }
  }, [visible, props.patches])
  return (
    <>
      <button
        className="ev-open"
        type="button"
        aria-haspopup="dialog"
        ref={trigger}
        onClick={() => show(true)}
      >
        {props.title === '提案依赖' ? (
          <>
            <GitFork size={14} />
            检查提案依赖
          </>
        ) : (
          <>
            {props.title === '测试变更审查' ? <FlaskConical size={14} /> : <Braces size={14} />}
            {props.title}
          </>
        )}
      </button>
      {visible && (
        <Dialog title={props.title} large close={() => show(false)}>
          <Feature>
            <Report
              {...props}
              openDiff={(path) => {
                target.current = path
                show(false)
              }}
              openSource={(path, start, end) => {
                show(false)
                props.openSource(path, start, end)
              }}
            />
          </Feature>
        </Dialog>
      )}
    </>
  )
}
