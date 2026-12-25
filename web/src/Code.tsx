import { Fragment, memo, useEffect, useRef, type ReactNode } from 'react'
import { ArrowUpRight, ChevronDown, FileCode2 } from 'lucide-react'
import type { Patch, Row } from './diff'

const tokens =
  /(#.*|\/\/.*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:def|class|if|else|elif|return|raise|from|import|in|not|None|True|False|and|or|assert|with|async|await|as|for|const|let|function|type|interface|export|new|throw|true|false|null|try|except|catch|finally|pass|break|continue|while|yield)\b|\b\d[\d_]*(?:\.\d+)?\b|\b[a-zA-Z_]\w*(?=\())/g

export const Code = memo(function Code({ text }: { text: string }) {
  // Render tokens as text nodes; repository contents never become HTML.
  if (text.length > 2500 || !text) return <code>{text}</code>
  const parts = text.split(tokens)
  return (
    <code>
      {parts.map((part, i) => {
        if (i % 2 === 0) return part
        const type = /^(#|\/\/)/.test(part)
          ? 'comment'
          : /^['"]/.test(part)
            ? 'string'
            : /^\d/.test(part)
              ? 'number'
              : parts[i + 1]?.startsWith('(') && !/^(?:if|def|in|return|for)$/.test(part)
                ? 'func'
                : 'keyword'
        return (
          <span key={i} className={'syntax-' + type}>
            {part}
          </span>
        )
      })}
    </code>
  )
})

export function Source({
  content,
  start = 0,
  end = 0,
}: {
  content: string
  start?: number
  end?: number
}) {
  const line = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (start) line.current?.scrollIntoView({ block: 'center' })
  }, [start, end, content])
  const lines = content.split(/\r?\n/)
  if (lines.at(-1) === '') lines.pop()
  return (
    <div className="code-scroll" tabIndex={0}>
      <div className="code-grid source-grid">
        {lines.length > 0 ? (
          lines.map((text, index) => (
            <div
              key={index}
              ref={index + 1 === start ? line : undefined}
              className={'source-row' + (index + 1 >= start && index + 1 <= end ? ' highlighted' : '')}
            >
              <span className="gutter">{index + 1}</span>
              {lines.length > 2500 ? <code>{text}</code> : <Code text={text} />}
            </div>
          ))
        ) : (
          <div className="empty">空文件</div>
        )}
      </div>
    </div>
  )
}

export function Counts({ added, deleted }: { added: number; deleted: number }) {
  return (
    <span className="counts">
      <span>+{added}</span>
      <span>−{deleted}</span>
    </span>
  )
}

type Annotation = { control: ReactNode; content: ReactNode }
export function DiffFile({
  file,
  openSource,
  annotate,
}: {
  file: Patch
  openSource?: () => void
  annotate?: (path: string, row: Row) => Annotation | undefined
}) {
  const first = file.rows.find((row) => row.before)
  return (
    <details open className="panel diff">
      <summary>
        <ChevronDown className="chevron" size={16} />
        <FileCode2 size={16} />
        <span className="file-path" title={file.path}>
          {file.path}
        </span>
        {file.created && <span className="new-file">新增</span>}
        {file.removed && <span className="removed-file">删除</span>}
        <Counts added={file.added} deleted={file.deleted} />
        {openSource && (
          <button
            className="icon-btn"
            aria-label={'查看原文件 ' + file.path}
            title={'查看原文件' + (first ? ':' + first.before : '')}
            onClick={(e) => {
              e.preventDefault()
              openSource()
            }}
          >
            <ArrowUpRight size={16} />
          </button>
        )}
      </summary>
      <div className="code-scroll" tabIndex={0} aria-label={file.path + ' 变更'}>
        <div className="code-grid">
          {file.rows.map((row, i) => {
            const { text, before, after, kind } = row
            const note = annotate?.(file.path, row)
            return kind === 'hunk' || kind === 'note' ? (
              <div className={'row ' + kind} key={i}>
                <span className="gutter"></span>
                <code>{text}</code>
              </div>
            ) : (
              <Fragment key={i}>
                <div className={'row ' + kind}>
                  <span className="gutter">{before ?? note?.control}</span>
                  <span className="gutter">{after ?? note?.control}</span>
                  <span className="sign">{kind === 'remove' ? '-' : kind === 'add' ? '+' : ''}</span>
                  <Code text={text} />
                </div>
                {note?.content}
              </Fragment>
            )
          })}
        </div>
      </div>
    </details>
  )
}
