import { useId, useRef, useState } from 'react'
import { Check, ChevronDown, Copy, Terminal } from 'lucide-react'
import type { Repo, Task } from './api'

type Binding = {
  task: Pick<Task, 'id' | 'repo_id' | 'review' | 'status' | 'mode' | 'context_digest'>
  repo: Pick<Repo, 'id' | 'revision'>
}

function hex(value: unknown, length: 32 | 64): value is string {
  return typeof value === 'string' && value.length === length && !/[^0-9a-f]/.test(value)
}

// The archive is not the authority for the expected values. Never interpolate
// a display name, user input, URL, local path, or a coerced/trimmed field.
export function verificationCommand({ task, repo }: Binding): string | null {
  const { id, review, mode, context_digest: context } = task
  if (
    task.status !== 'approved' ||
    review?.decision !== 'approve' ||
    review.handoff_version !== 2 ||
    task.repo_id !== repo.id ||
    (mode !== 'demo' && mode !== 'remote' && mode !== 'external') ||
    (mode === 'external'
      ? context != null || !hex(review.intake_digest, 64)
      : review.intake_digest != null) ||
    !hex(id, 32) ||
    !hex(review.base_revision, 64) ||
    review.base_revision !== repo.revision ||
    !hex(review.patch_sha256, 64) ||
    ((mode === 'remote' || context != null) && !hex(context, 64))
  )
    return null

  return [
    'python -I -S scripts/verify_handoff.py',
    'repomind-' + id + '-handoff.zip',
    '--expect-task',
    id,
    '--expect-base',
    review.base_revision,
    '--expect-patch',
    review.patch_sha256,
    ...(context ? ['--expect-context', context] : []),
    ...(review.intake_digest ? ['--expect-intake', review.intake_digest] : []),
  ].join(' ')
}

function Command({ command }: { command: string }) {
  const [status, setStatus] = useState<'idle' | 'pending' | 'copied' | 'manual'>('idle')
  const code = useRef<HTMLElement>(null)
  function selectCommand() {
    const selection = window.getSelection()
    const current = code.current
    if (!current || !selection) return
    current.focus({ preventScroll: true })
    const range = document.createRange()
    range.selectNodeContents(current)
    selection.removeAllRanges()
    selection.addRange(range)
  }
  async function copy() {
    setStatus('pending')
    try {
      await navigator.clipboard.writeText(command)
      setStatus('copied')
    } catch {
      setStatus('manual')
      selectCommand()
    }
  }
  return (
    <>
      <p>
        在可信的 RepoMind 项目根目录运行。若交付包在其他位置，将 ZIP
        文件名替换为加引号的实际路径，保留其余参数。
      </p>
      <code
        dir="ltr"
        ref={code}
        tabIndex={0}
        aria-label="离线复核命令"
        onKeyDown={(event) => {
          if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
            event.preventDefault()
            selectCommand()
          }
        }}
      >
        {command}
      </code>
      <button
        type="button"
        className="btn"
        aria-label="复制复核命令"
        disabled={status === 'pending'}
        onClick={copy}
      >
        {status === 'copied' ? <Check size={14} /> : <Copy size={14} />}
        {status === 'pending' ? '正在复制…' : '复制复核命令'}
      </button>
      <div className="copy-feedback" role="status">
        {status === 'copied'
          ? '已复制复核命令。'
          : status === 'manual'
            ? '复制失败，请手动复制上方命令。'
            : ''}
      </div>
    </>
  )
}

export function VerifyHandoff({ task, repo }: Binding) {
  const id = useId()
  const [expanded, setExpanded] = useState(false)
  const command = verificationCommand({ task, repo })
  const legacy = task.review?.handoff_version == null || task.review.handoff_version === 1
  const missing =
    !task.review?.base_revision ||
    !task.review.patch_sha256 ||
    (task.mode === 'external' && !task.review.intake_digest) ||
    (task.mode === 'remote' && !task.context_digest)
  return (
    <div className="handoff-check">
      <button
        className="check-toggle"
        type="button"
        aria-expanded={expanded}
        aria-controls={expanded ? id : undefined}
        onClick={() => setExpanded(!expanded)}
      >
        <Terminal size={15} />
        离线复核
        <ChevronDown size={15} />
      </button>
      {expanded && (
        <section id={id} aria-label="离线复核说明">
          {command ? (
            <Command key={command} command={command} />
          ) : (
            <p className="check-warning">
              {legacy
                ? '历史记录不含新版交付校验信息'
                : missing
                  ? '历史记录缺少必要的审批或外发摘要'
                  : '记录格式异常或与当前仓库基线不一致'}
              ，无法生成绑定命令。仍可下载交付包。
            </p>
          )}
          <p className="check-note">
            复核仅在内存中核对交付内容，不验证签名，不执行源码或测试，不替代 CI。
          </p>
        </section>
      )}
    </div>
  )
}
