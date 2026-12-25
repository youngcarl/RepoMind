import type { TaskEvent } from './api'

// RepoMind emits one JSON object per SSE frame. Accept both CRLF and LF,
// ignore keepalives and never append replayed frames on reconnect.
export async function consumeEvents(response: Response, after: number, emit: (item: TaskEvent) => void) {
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream'))
    throw Error('事件流不可用')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = '',
    cursor = after
  try {
    while (true) {
      const { value, done } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      const frames = pending.split(/\r?\n\r?\n/)
      pending = frames.pop() ?? ''
      if (pending.length > 1_048_576) throw Error('事件过长')
      for (const frame of frames) {
        const payload = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
          .join('\n')
        if (!payload) continue
        const item: TaskEvent = JSON.parse(payload)
        if (
          !Number.isSafeInteger(item.seq) ||
          !Array.isArray(item.paths) ||
          typeof item.message !== 'string' ||
          typeof item.kind !== 'string' ||
          typeof item.at !== 'string'
        )
          throw Error('事件格式异常')
        if (item.seq <= cursor) continue
        if (item.seq !== cursor + 1) throw Error('事件缺失，需要重新同步')
        emit(item)
        cursor = item.seq
      }
      if (done) break
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
