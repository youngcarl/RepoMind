import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createApi, ApiContext, type Session } from './api'
import { QuotaBadge, QuotaPanel } from './Quota'
import { quotaFixture as quota } from './quota-fixture'

const team: Session = {
  workspace: 'Lab',
  actor: 'Dev',
  role: 'developer',
  demo: false,
  remote_enabled: true,
  model: 'local-fixture',
  verification_enabled: true,
}
const renderQuota = (
  request: (path: string, opts: RequestInit) => Promise<Response>,
  initial = team,
) => {
  vi.stubGlobal('fetch', request)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const api = createApi({ key: 'test-only' }, () => {})
  function view(session: Session) {
    return (
      <QueryClientProvider client={client}>
        <ApiContext.Provider value={api}>
          <QuotaBadge session={session} running={false} expanded={false} open={() => {}} />
          <QuotaPanel session={session} />
        </ApiContext.Provider>
      </QueryClientProvider>
    )
  }
  const { rerender } = render(view(initial))
  return (next: Session) => rerender(view(next))
}
const panel = () => within(screen.getByRole('region', { name: '工作区请求额度' }))
const refresh = () => fireEvent.click(panel().getByRole('button', { name: '刷新请求额度' }))
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('shares one authenticated reading and manually refreshes an unlimited allowance', async () => {
  const calls: { path: string; headers: Headers }[] = []
  renderQuota(async (path, opts) => {
    calls.push({ path, headers: new Headers(opts.headers) })
    return Response.json(
      calls.length === 1 ? quota : { ...quota, used: 77, limit: null, remaining: null },
    )
  })
  await panel().findByText('已登记 3 / 10 次')
  expect(panel().getByText('剩余 7 次')).toBeTruthy()
  expect(calls).toHaveLength(1)
  expect(calls[0].path).toBe('/api/quota')
  expect(calls[0].headers.get('Authorization')).toBe('Bearer test-only')
  refresh()
  await panel().findByText('已登记 77 次')
  expect(panel().getByText('未设上限')).toBeTruthy()
  expect(panel().queryByRole('progressbar')).toBeNull()
  expect(screen.getByRole('button', { name: '今日请求额度' }).textContent).toContain('未设上限')
  expect(calls).toHaveLength(2)
})
it('makes no requests in demo or disabled sessions and isolates workspace and role caches', async () => {
  const request = vi.fn(async () => Response.json(quota))
  const update = renderQuota(request, { ...team, demo: true })
  expect(screen.queryByRole('region', { name: '工作区请求额度' })).toBeNull()
  update({ ...team, remote_enabled: false })
  expect(request).not.toHaveBeenCalled()
  update(team)
  await panel().findByText('剩余 7 次')
  update({ ...team, workspace: 'Other' })
  expect(panel().queryByText('剩余 7 次')).toBeNull()
  await panel().findByText('剩余 7 次')
  update({ ...team, workspace: 'Other', role: 'reviewer' })
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
})
it('never substitutes zero or stale data on failed or malformed responses and supports recovery', async () => {
  let count = 0
  renderQuota(async () => {
    count++
    if (count === 2) return Response.json({ detail: 'temporary' }, { status: 503 })
    if (count === 3) return Response.json({ ...quota, remaining: 0, exhausted: false })
    if (count === 4) return Response.json({ ...quota, remaining: 0, used: 10, exhausted: true })
    return Response.json(quota)
  })
  await panel().findByText('剩余 7 次')
  refresh()
  await panel().findByText(/暂无可用额度数据/)
  expect(panel().queryByText('剩余 7 次')).toBeNull()
  refresh()
  await waitFor(() => expect(count).toBe(3))
  await panel().findByText(/暂无可用额度数据/)
  refresh()
  await panel().findByText('今日额度已用尽')
  expect(panel().getByText('剩余 0 次')).toBeTruthy()
})
it('refetches across the advertised UTC boundary without waiting for the normal interval', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-03-01T23:59:59Z'))
  let count = 0
  renderQuota(async () =>
    Response.json(
      ++count === 1
        ? quota
        : { ...quota, day: '2026-03-02', reset_at: '2026-03-03T00:00:00Z', used: 0, remaining: 10 },
    ),
  )
  await act(async () => vi.advanceTimersByTimeAsync(50).then(() => {}))
  expect(count).toBe(1)
  await act(async () => vi.advanceTimersByTimeAsync(1300).then(() => {}))
  expect(count).toBe(2)
  expect(panel().getByText('剩余 10 次')).toBeTruthy()
})
