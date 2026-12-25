import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiContext, createApi, type Impact, type Repo } from './api'
import { ImpactView } from './ImpactView'

const root = 'shop/pricing.py',
  other = 'tests/test_checkout.py',
  caller = 'shop/checkout.py',
  base = 'shop/orders.py'
const importer = (path: string, ...chain: string[]) => ({
  path,
  chain: [path, ...chain],
  distance: chain.length,
  is_test: false,
})
const fixture: Impact = {
  roots: [root, other],
  affected: [
    importer(caller, root),
    importer('api.py', caller, root),
    importer('cli.py', 'api.py', caller, root),
  ],
  dependencies: [
    { source: root, target: base },
    { source: other, target: caller },
    { source: other, target: root },
  ],
  tests: [other],
  unsupported: [],
}
afterEach(cleanup)

async function show(data: Impact) {
  const api = createApi({}, () => {})
  api.taskImpact = vi.fn(async () => data)
  const paths = new Set([
    ...data.roots,
    ...data.affected.map((i) => i.path),
    ...data.dependencies.map((d) => d.target),
  ])
  const repo: Repo = {
    id: 'snapshot',
    name: 'demo',
    sample: true,
    revision: 'rev',
    created_at: '2026-02-01',
    symbols: 0,
    edges: data.dependencies,
    files: [...paths].map((path) => ({ path, language: 'Python', lines: 1 })),
  }
  const openPath = vi.fn()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <ImpactView repo={repo} target={{ kind: 'task', id: 't1' }} openPath={openPath} />
      </ApiContext.Provider>
    </QueryClientProvider>,
  )
  await screen.findByRole('region', { name: '影响分析结果' })
  return { user: userEvent.setup(), openPath }
}
function path() {
  return within(screen.getByRole('list', { name: '导入路径' }))
    .getAllByRole('button')
    .map((node) => node.getAttribute('aria-label')?.slice('打开源码 '.length))
}
const button = (name: string) => screen.getByRole('button', { name })

it('draws direct and indirect import evidence in the actual dependency direction', async () => {
  const { user, openPath } = await show(fixture)
  expect(path()).toEqual([caller, root, base])
  await user.click(button('查看引用路径 cli.py'))
  expect(path()).toEqual(['cli.py', 'api.py', caller, root])
  await user.click(button('打开源码 api.py'))
  expect(openPath).toHaveBeenCalledWith('api.py')
})
it('isolates root-specific dependencies while listing candidates across the patch', async () => {
  const { user, openPath } = await show(fixture)
  await user.click(button('选择变更文件 ' + other))
  expect(path()).toEqual([other, caller])
  expect(button('直接依赖').getAttribute('aria-pressed')).toBe('true')
  await user.click(button('查看依赖路径 ' + root))
  expect(path()).toEqual([other, root])
  await user.click(button('受影响文件'))
  expect(screen.queryByRole('button', { name: /查看引用路径/ })).toBeNull()
  await user.click(button('相关测试'))
  expect(screen.getByText(/不代表测试通过/)).toBeTruthy()
  await user.click(button('打开测试源码 ' + other))
  expect(openPath).toHaveBeenCalledWith(other)
})
it('does not close a visible import cycle with a fabricated third hop', async () => {
  const { user } = await show({ ...fixture, dependencies: [{ source: root, target: caller }] })
  expect(path()).toEqual([caller, root])
  await user.click(button('直接依赖'))
  expect(path()).toEqual([root, caller])
})
it('filters larger importer sets without losing the path, and calls out unsupported roots', async () => {
  const affected = Array.from({ length: 12 }, (_, i) => importer('module-' + i + '.py', root))
  const { user } = await show({ ...fixture, affected, unsupported: [other] })
  await user.type(screen.getByRole('searchbox', { name: '筛选路径' }), '11')
  expect(screen.getAllByRole('button', { name: /查看引用路径/ })).toHaveLength(1)
  await user.click(button('查看引用路径 module-11.py'))
  expect(path()[0]).toEqual('module-11.py')
  await user.click(button('选择变更文件 ' + other))
  expect(screen.getByText(/未解析该文件/)).toBeTruthy()
})
