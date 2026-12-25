import { useMutation } from '@tanstack/react-query'
import {
  AlertCircle,
  CheckCircle2,
  CircleDashed,
  CircleMinus,
  CircleX,
  Clock3,
  Download,
  LoaderCircle,
  X,
} from 'lucide-react'
import { useLayoutEffect, useId, useRef, type ReactNode } from 'react'
import { useApi, type Task } from './api'

export function Mark() {
  return (
    <div className="brand">
      <svg viewBox="0 0 36 36" width="31" height="31" fill="none" aria-hidden="true">
        <defs>
          <linearGradient id="markPaint" x1="2" y1="0" x2="34" y2="35" gradientUnits="userSpaceOnUse">
            <stop stopColor="#6975FF" />
            <stop offset="1" stopColor="#363ADA" />
          </linearGradient>
        </defs>
        <path
          fill="url(#markPaint)"
          d="M0 15C0 3 3 0 15 0h6c12 0 15 3 15 15v6c0 12-3 15-15 15h-6C3 36 0 33 0 21Z"
        />
        <path d="M17 7 6 13.5v9L17 29V19l-5-2.9V22l-2.5-1.5v-5L17 11Z" fill="white" />
        <path d="M19 7v4l7.5 4.5v5L24 22v-5.9L19 19v10l11-6.5v-9Z" fill="#DADCFF" />
      </svg>
      RepoMind
    </div>
  )
}
export function Busy({ label = '正在加载' }: { label?: string }) {
  return (
    <div className="busy" role="status">
      <LoaderCircle size={17} className="spin" />
      {label}…
    </div>
  )
}
export function Problem({ error, retry }: { error: Error; retry?: () => void }) {
  return (
    <div className="error" role="alert">
      <AlertCircle size={16} />
      <span>{error.message}</span>
      {retry && (
        <button className="link" onClick={retry}>
          重试
        </button>
      )}
    </div>
  )
}
export function Dialog({
  title,
  children,
  close,
  busy = false,
  large = false,
  tools,
}: {
  tools?: ReactNode
  title: string
  children: ReactNode
  close: () => void
  busy?: boolean
  large?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  // Native close can restore the opener only while the dialog is connected.
  // Close during React's layout cleanup, before removal (and before any
  // replacement dialog opens). Never queue focus that could steal it later.
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
    }
  }, [])
  return (
    <dialog
      className={large ? 'large' : ''}
      ref={ref}
      aria-labelledby={id}
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) close()
      }}
      onClick={(event) => {
        if (!busy && event.target === event.currentTarget) close()
      }}
    >
      <div className="dialog-body">
        <header>
          <h2 id={id}>{title}</h2>
          {tools}
          <button type="button" disabled={busy} aria-label="关闭" className="icon-btn" onClick={close}>
            <X size={18} />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  )
}
export function DownloadButton({ kind, id }: { kind: 'patch' | 'archive' | 'handoff'; id: string }) {
  const api = useApi()
  const download = useMutation({ mutationFn: () => api.download(id, kind) })
  return (
    <div className="download">
      <button
        className={kind === 'patch' ? 'btn primary' : 'btn'}
        disabled={download.isPending}
        onClick={() => download.mutate()}
      >
        <Download size={15} />
        {download.isPending
          ? '正在下载'
          : { patch: '下载补丁', archive: '下载源码', handoff: '下载交付包' }[kind]}
      </button>
      {download.error && <Problem error={download.error} />}
    </div>
  )
}
export const statusLabels = {
  queued: '已排队',
  running: '执行中',
  pending_review: '待评审',
  approved: '已通过',
  rejected: '已驳回',
  failed: '失败',
  cancelled: '已取消',
}
export function Status({ status, small = false }: { status: Task['status']; small?: boolean }) {
  const Icon = {
    queued: CircleDashed,
    running: LoaderCircle,
    pending_review: Clock3,
    approved: CheckCircle2,
    rejected: CircleX,
    failed: AlertCircle,
    cancelled: CircleMinus,
  }[status]
  return (
    <span title={statusLabels[status]} className={'status ' + status + (small ? ' mini' : '')}>
      <Icon size={small ? 15 : 13} className={status === 'running' ? 'spin' : ''} />
      {!small && statusLabels[status]}
    </span>
  )
}
export function stamp(at: string, seconds = false) {
  const date = new Date(at)
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: seconds ? '2-digit' : undefined,
    hourCycle: 'h23',
  })
}
export function isWorking(task: Task) {
  return task.status === 'queued' || task.status === 'running'
}
export const roleName = { reviewer: '评审人', developer: '开发者' }
export function refLabel(start: number, end: number) {
  return ':' + start + (end > start ? '–' + end : '')
}

export function titleOf(task: Task) {
  const first = task.prompt.split(/[，。\n；]/)[0].trim()
  if (first.length < 6) return task.prompt
  return first
}
