import type { Repo } from './api'
export function defaultPair(repos: Repo[], current?: Repo): { base: string; head?: string } {
  const first = current ?? repos[0]
  if (!first) return { base: '' }
  const second = repos.find((r) => r.id !== first.id)
  if (!second) return { base: first.id }
  return Date.parse(first.created_at) > Date.parse(second.created_at)
    ? { base: second.id, head: first.id }
    : { base: first.id, head: second.id }
}
