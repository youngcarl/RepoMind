export type Row = {
  kind: 'add' | 'remove' | 'plain' | 'hunk' | 'note'
  before?: number
  after?: number
  text: string
}
export type Patch = {
  path: string
  added: number
  deleted: number
  rows: Row[]
  created: boolean
  removed: boolean
}

const pathFrom = (header: string) =>
  header
    .slice(4)
    .split('\t')[0]
    .replace(/^[ab]\//, '')

export function parseDiff(diff: string): Patch[] {
  const lines = diff.replace(/\r\n/g, '\n').split('\n')
  const patches: Patch[] = []
  let file: Patch | undefined
  let before = 0,
    after = 0,
    oldLeft = 0,
    newLeft = 0
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (!oldLeft && !newLeft && line.startsWith('--- ') && lines[i + 1]?.startsWith('+++ ')) {
      const from = pathFrom(line),
        to = pathFrom(lines[++i])
      file = {
        path: to === '/dev/null' ? from : to,
        added: 0,
        deleted: 0,
        rows: [],
        created: from === '/dev/null',
        removed: to === '/dev/null',
      }
      patches.push(file)
      continue
    }
    if (!file) continue
    const hunk = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/)
    if (hunk) {
      before = Number(hunk[1])
      after = Number(hunk[3])
      oldLeft = Number(hunk[2] ?? 1)
      newLeft = Number(hunk[4] ?? 1)
      file.rows.push({ kind: 'hunk', text: line })
      continue
    }
    const text = line.slice(1)
    if (line.startsWith('-') && oldLeft > 0) {
      file.rows.push({ kind: 'remove', text, before: before++ })
      oldLeft--
      file.deleted++
    } else if (line.startsWith('+') && newLeft > 0) {
      file.rows.push({ kind: 'add', text, after: after++ })
      newLeft--
      file.added++
    } else if (line.startsWith(' ') && oldLeft > 0 && newLeft > 0) {
      file.rows.push({ kind: 'plain', text, before: before++, after: after++ })
      oldLeft--
      newLeft--
    } else if (line.startsWith('\\')) {
      file.rows.push({ kind: 'note', text: line })
    }
  }
  return patches
}

export async function patchDigest(diff: string) {
  if (!globalThis.crypto?.subtle?.digest)
    throw new Error('此页面无法核对补丁摘要，请使用 HTTPS 或 localhost 打开工作台后重试。')
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(diff))
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('')
}
