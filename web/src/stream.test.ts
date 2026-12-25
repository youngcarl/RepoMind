import { expect, it } from 'vitest'
import { consumeEvents } from './stream'
import { createApi, type TaskEvent } from './api'

function frame(seq: number) {
  return (
    'id: ' +
    seq +
    '\r\ndata: ' +
    JSON.stringify({ seq, at: '2026-01-01', kind: 'step', paths: [], message: '代码轨迹 ' + seq }) +
    '\r\n\r\n'
  )
}

function streaming(data: string) {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      const bytes = new TextEncoder().encode(data)
      for (let i = 0; i < bytes.length; i += 3) controller.enqueue(bytes.slice(i, i + 3))
      controller.close()
    },
  })
  return new Response(stream, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } })
}
it('handles split UTF-8 codepoints, CRLF, comments and reconnect duplicates', async () => {
  const items: TaskEvent[] = []
  await consumeEvents(streaming(': pulse\n\n' + frame(1) + frame(2) + frame(2) + frame(3)), 1, (item) =>
    items.push(item),
  )
  expect(items.map((item) => item.message)).toEqual(['代码轨迹 2', '代码轨迹 3'])
})
it('detects gaps instead of silently showing an incomplete timeline', async () => {
  await expect(consumeEvents(streaming(frame(4)), 2, () => {})).rejects.toThrow('事件缺失')
})
it('sends authorization and cursor without putting credentials into the stream URL', async () => {
  const original = globalThis.fetch
  let address = '',
    bearer = ''
  try {
    globalThis.fetch = async (input, init) => {
      address = String(input)
      bearer = new Headers(init?.headers).get('Authorization') || ''
      return streaming(frame(8))
    }
    const items: TaskEvent[] = []
    const api = createApi({ key: 'test-only' }, () => {})
    await api.stream('task id', 7, new AbortController().signal, (item) => items.push(item))
    expect(address).toBe('/api/tasks/task%20id/stream?after=7')
    expect(bearer).toBe('Bearer test-only')
    expect(items).toHaveLength(1)
  } finally {
    globalThis.fetch = original
  }
})
