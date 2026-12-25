import { beforeEach, afterEach, vi, expect, it } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  ApiContext,
  createApi,
  type Explained,
  type IdentifierAlignment,
  type RetrievalMode,
  type SearchDiagnostics,
  type Repo,
} from './api'
import { SearchBox } from './SearchBox'

const repo: Repo = {
  id: 'repo+id',
  name: 'orbit',
  revision: 'r',
  sample: false,
  created_at: '2026-01-01',
  files: [],
  edges: [],
  symbols: 0,
}
const source = {
  path: 'shop/x.py',
  start: 3,
  end: 8,
  symbol: 'checkout',
  snippet: '<img src=x> return 10',
}
const primary: Explained = {
  ...source,
  score: 8.75,
  direct: 8.25,
  graph: 0.5,
  raw_rank: 3,
  rank: 1,
  exact: true,
  multiplier: 0.5,
  kinds: ['symbol', 'path'],
  terms: [{ term: 'checkout', fields: ['symbol', 'path'], contribution: 3, expanded: true }],
  omitted: 2,
  omitted_contribution: 1.5,
  via: { direction: 'imports', path: 'shop/api.py' },
}
const secondary: Explained = {
  ...source,
  path: 'runtime/test.py',
  rank: 2,
  raw_rank: 1,
  score: 0.002,
  direct: 0,
  graph: 0.002,
  exact: false,
  multiplier: 1,
  kinds: [],
  terms: [],
  omitted: 0,
  omitted_contribution: 0,
  via: { direction: 'imported_by', path: 'shop/x.py' },
}
const results = (mode: RetrievalMode): SearchDiagnostics => ({
  mode,
  candidates: 112,
  matched: 10,
  terms: ['结算', 'checkout'],
  results:
    mode === 'full'
      ? [primary, secondary]
      : [
          {
            ...primary,
            score: 1.5,
            direct: 1.5,
            graph: 0,
            multiplier: 1,
            kinds: ['body'],
            terms: [{ term: '结算', fields: ['body'], expanded: false, contribution: 1.5 }],
            exact: false,
            omitted: 0,
            omitted_contribution: 0,
            via: null,
          },
        ],
})
type Payload = { query: string; mode: RetrievalMode }
function mount(
  reply: (p: Payload) => Response | Promise<Response> = (p) => Response.json(results(p.mode)),
) {
  const user = userEvent.setup()
  const open = vi.fn()
  const calls: {
    url: string
    payload?: Payload
    headers: Headers
    signal?: AbortSignal | null
    method?: string
  }[] = []
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const payload = init.body ? JSON.parse(String(init.body)) : undefined
    calls.push({
      url,
      payload,
      signal: init.signal,
      headers: new Headers(init.headers),
      method: init.method,
    })
    if (payload) return reply(payload)
    return Response.json([source])
  })
  const api = createApi({ key: 'fixture-token' }, () => {})
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <SearchBox repo={repo} open={open} close={() => {}} />
      </ApiContext.Provider>
    </QueryClientProvider>,
  )
  return { open, calls, user, input: screen.getByRole('searchbox', { name: '搜索代码' }) }
}
const button = (name: string) => screen.getByRole('button', { name })
const find = (name: string) => screen.findByRole('button', { name })
beforeEach(() => {
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('keeps ordinary search on GET and permits direct keyboard navigation without diagnostic calls', async () => {
  const { input, user, calls, open } = mount()
  expect(document.activeElement).toBe(input)
  expect(button('检索诊断').getAttribute('aria-pressed')).toBe('false')
  expect(screen.queryByRole('group', { name: '检索模式' })).toBeNull()
  await user.type(input, 'price + tax')
  await screen.findByRole('button', { name: /shop\/x.py/ })
  await user.keyboard('{Enter}')
  expect(open).toHaveBeenCalledWith(source)
  expect(calls.map((c) => c.url)).toEqual(['/api/repos/repo%2Bid/search?q=price%20%2B%20tax'])
})
it('explains rank, expansion, field priority and numerical contributions; opens the root in the right direction', async () => {
  const { input, user, calls, open } = mount()
  await user.click(button('检索诊断'))
  await user.type(input, '  订单 + 结算 ')
  await user.click(await find('查看评分 #1'))
  expect(calls).toHaveLength(1)
  expect(calls[0].url).toBe('/api/repos/repo%2Bid/search/diagnose')
  expect(calls[0].method).toBe('POST')
  expect(calls[0].headers.get('Authorization')).toBe('Bearer fixture-token')
  expect(calls[0].payload).toEqual({ query: '订单 + 结算', mode: 'full' })
  expect(screen.getByText('共 112 个片段 · 命中 10 · 展示 2')).toBeTruthy()
  const region = screen.getByRole('region', { name: '评分依据 #1' })
  for (const text of [
    '总分排名 #3',
    '文件多样化后 #1',
    '8.75',
    '8.25',
    '0.5',
    '× 0.5',
    '精确命中 +6',
    '仅给符号加权',
    '词典扩展',
    '其余 2 个词合计',
    '1.5',
  ])
    expect(region.textContent).toContain(text)
  expect(region.querySelector('.search-via div')?.textContent).toBe('shop/api.pyshop/x.py')
  expect(document.querySelector('img')).toBeNull()
  await user.click(button('查看依赖来源 shop/api.py'))
  expect(open).toHaveBeenCalledWith({ path: 'shop/api.py', start: 0, end: 0 })
  await user.click(button('查看评分 #2'))
  expect(button('查看评分 #1').getAttribute('aria-expanded')).toBe('false')
  const next = screen.getByRole('region', { name: '评分依据 #2' })
  expect(next.querySelector('.search-via div')?.textContent).toBe('runtime/test.pyshop/x.py')
  expect(within(next).getByText('本文件导入来源文件')).toBeTruthy()
  expect(within(next).queryByRole('table')).toBeNull()
})
it('navigates filtered results and modes by keyboard and restores ordinary search on toggle', async () => {
  const { input, user, calls, open } = mount()
  await user.click(button('检索诊断'))
  await user.type(input, '结算')
  await find('定位结果 #1')
  await user.keyboard('{ArrowDown}{ArrowDown}')
  expect(document.activeElement).toBe(button('定位结果 #2'))
  await user.keyboard('{Enter}')
  expect(open).toHaveBeenCalledWith(secondary)
  await user.keyboard('{ArrowUp}{ArrowUp}')
  expect(document.activeElement).toBe(input)
  await user.click(button('关闭图扩展'))
  await screen.findByText('评分 1.5')
  await user.keyboard('{ArrowRight}')
  expect(button('仅正文').getAttribute('aria-pressed')).toBe('true')
  await user.click(await find('查看评分 #1'))
  expect(screen.queryByText('词典扩展')).toBeNull()
  expect(screen.queryByText('依赖扩展')).toBeNull()
  expect(calls.map((c) => c.payload?.mode)).toEqual(['full', 'lexical', 'body'])
  await user.click(button('检索诊断'))
  await screen.findByRole('button', { name: /shop\/x.py/ })
  expect(calls.at(-1)?.url).toContain('/search?q=')
})
it('ignores a slow full-mode result after selecting a different retrieval method', async () => {
  let release!: (r: Response) => void
  const pending = new Promise<Response>((resolve) => {
    release = resolve
  })
  const { input, user, calls } = mount((p) =>
    p.mode === 'full' ? pending : Response.json(results(p.mode)),
  )
  await user.click(button('检索诊断'))
  await user.type(input, '结算')
  await waitFor(() => expect(calls).toHaveLength(1))
  await user.click(button('仅正文'))
  await screen.findByText('评分 1.5')
  expect(calls[0].signal?.aborted).toBe(true)
  await act(async () => {
    release(Response.json(results('full')))
    await pending
  })
  expect(screen.queryByRole('button', { name: '定位结果 #2' })).toBeNull()
})
it('retries diagnostics without issuing a plain GET and correctly reports zero matches', async () => {
  let attempts = 0
  const { user, input, calls } = mount((p) =>
    ++attempts === 1
      ? Response.json({ detail: '检索超时' }, { status: 503 })
      : Response.json({ ...results(p.mode), matched: 0, results: [] }),
  )
  await user.click(button('检索诊断'))
  await user.type(input, '无匹配')
  await screen.findByText('检索超时')
  await user.click(button('重试'))
  await screen.findByText('共 112 个片段 · 命中 0 · 展示 0')
  expect(calls.map((c) => c.method)).toEqual(['POST', 'POST'])
})
it('waits for composition end before sending a Chinese search', async () => {
  const { user, input, calls } = mount()
  await user.click(button('检索诊断'))
  fireEvent.compositionStart(input)
  fireEvent.change(input, { target: { value: 'jie' } })
  await act(async () => {
    await new Promise((r) => setTimeout(r, 320))
  })
  expect(calls).toHaveLength(0)
  fireEvent.change(input, { target: { value: '结' } })
  fireEvent.compositionEnd(input)
  await find('定位结果 #1')
  expect(calls.map((c) => c.payload?.query)).toEqual(['结'])
})

const alignment: IdentifierAlignment = {
  query: 'checkout',
  target: 'check_out',
  field: 'symbol',
  rule: 'compact',
  contribution: 2.5,
}
function enhanced(match: IdentifierAlignment = alignment): SearchDiagnostics {
  return {
    ...results('full'),
    mode: 'identifier',
    results: [
      {
        ...primary,
        score: primary.score + match.contribution,
        identifier: match.contribution,
        alignment: match,
      },
      { ...secondary, identifier: 0, alignment: null },
    ],
  }
}
const diagnostic = (payload: Payload) =>
  Response.json(payload.mode === 'identifier' ? enhanced() : results(payload.mode))
it('adds a fourth diagnostic-only mode using the existing authenticated endpoint and an independent offline report link', async () => {
  const { input, user, calls, open } = mount(diagnostic)
  expect(screen.queryByRole('link', { name: '查看标识符实验报告' })).toBeNull()
  await user.click(button('检索诊断'))
  expect(button('完整检索').getAttribute('aria-pressed')).toBe('true')
  const group = within(screen.getByRole('group', { name: '检索模式' }))
  expect(group.getAllByRole('button').map((item) => item.textContent)).toEqual([
    '完整检索',
    '关闭图扩展',
    '仅正文',
    '标识符增强',
  ])
  await user.click(button('标识符增强'))
  expect(screen.getByText(/不影响普通搜索、模型上下文或审批/)).toBeTruthy()
  const link = screen.getByRole('link', { name: '查看标识符实验报告' })
  expect(link.getAttribute('href')).toBe('/identifier-lab.html')
  expect(link.getAttribute('target')).toBe('_blank')
  expect(link.getAttribute('rel')).toBe('noopener noreferrer')
  expect(calls).toHaveLength(0)
  await user.type(input, '  checkout  ')
  await user.click(await find('查看评分 #1'))
  expect(calls).toHaveLength(1)
  expect(calls[0].payload).toEqual({ query: 'checkout', mode: 'identifier' })
  expect(calls[0].method).toBe('POST')
  expect(calls[0].url).toBe('/api/repos/repo%2Bid/search/diagnose')
  expect(calls[0].headers.get('Authorization')).toBe('Bearer fixture-token')
  const panel = screen.getByRole('region', { name: '评分依据 #1' })
  expect(panel.querySelector('.score-equation')?.textContent?.replace(/\s+/g, '')).toBe(
    '直接分8.25+依赖加分0.5+标识符加分2.5=总分11.25',
  )
  const segments = panel.querySelectorAll<HTMLElement>('.score-bar span')
  expect(segments.length).toBe(3)
  expect(Number(segments[2].style.flexGrow)).toBeCloseTo(2.5 / 11.25)
  expect(within(panel).getByText(/不沿依赖关系传播/)).toBeTruthy()
  expect(within(panel).getByText('来源文件导入本文件')).toBeTruthy()
  expect(within(panel).getByText(/精确命中/)).toBeTruthy()
  const match = within(panel).getByRole('region', { name: '标识符匹配 #1' })
  for (const expected of ['忽略分隔符', '贡献 +2.5', '查询', 'checkout', '符号', 'check_out'])
    expect(within(match).getByText(expected)).toBeTruthy()
  await user.click(button('查看评分 #2'))
  const unmatched = screen.getByRole('region', { name: '评分依据 #2' })
  expect(unmatched.textContent).toContain('未匹配标识符，本项不加分。')
  expect(unmatched.querySelector('.score-equation')?.textContent?.replace(/\s+/g, '')).toBe(
    '直接分0+依赖加分0.002+标识符加分0=总分0.002',
  )
  expect(within(unmatched).queryByRole('region', { name: '标识符匹配 #2' })).toBeNull()
  await user.click(button('定位结果 #1'))
  expect(open).toHaveBeenCalledWith(enhanced().results[0])
  await user.click(button('检索诊断'))
  await screen.findByRole('button', { name: /shop\/x.py/ })
  expect(calls.at(-1)?.url).toContain('/search?q=checkout')
  expect(screen.queryByRole('link', { name: '查看标识符实验报告' })).toBeNull()
})
it.each([
  ['initials', '首字母', 'symbol', 'sco', 'submitCheckoutOrder'],
  ['typo', '单处拼写差异', 'symbol', 'checkuot', 'checkout'],
  ['suffix', '路径后缀', 'path', 'checkout.py', 'shop/<img onerror=oops()>/checkout.py'],
] as const)(
  'explains the best %s match as text, preserving the original query and target',
  async (rule, label, field, q, target) => {
    const { input, user } = mount(() =>
      Response.json(enhanced({ ...alignment, query: q, target, field, rule })),
    )
    await user.click(button('检索诊断'))
    await user.click(button('标识符增强'))
    await user.type(input, q)
    await user.click(await find('查看评分 #1'))
    const panel = within(screen.getByRole('region', { name: '标识符匹配 #1' }))
    expect(panel.getByText(label)).toBeTruthy()
    expect(panel.getByText(field === 'symbol' ? '符号' : '路径')).toBeTruthy()
    expect(panel.getByText(q)).toBeTruthy()
    expect(panel.getByText(target)).toBeTruthy()
    expect(document.querySelector('img')).toBeNull()
  },
)
it('keeps the old modes independent and supports keyboard wraparound, Home and End', async () => {
  const { user, input } = mount(diagnostic)
  await user.click(button('检索诊断'))
  await user.click(button('完整检索'))
  await user.keyboard('{ArrowLeft}')
  expect(document.activeElement).toBe(button('标识符增强'))
  await user.keyboard('{ArrowRight}')
  expect(document.activeElement).toBe(button('完整检索'))
  await user.keyboard('{End}')
  expect(document.activeElement).toBe(button('标识符增强'))
  await user.type(input, 'checkout')
  await user.click(await find('查看评分 #1'))
  expect(screen.getByRole('region', { name: '标识符匹配 #1' })).toBeTruthy()
  await user.click(button('标识符增强'))
  await user.keyboard('{Home}')
  expect(document.activeElement).toBe(button('完整检索'))
  await user.click(await find('查看评分 #1'))
  expect(screen.queryByText(/标识符加分/)).toBeNull()
  expect(document.querySelectorAll('.score-bar span')).toHaveLength(2)
  expect(document.querySelector('.score-equation')?.textContent?.replace(/\s+/g, '')).toBe(
    '直接分8.25+依赖加分0.5=总分8.75',
  )
})
it.each([
  { identifier: undefined },
  { alignment: null },
  { alignment: { ...alignment, rule: 'unsupported' } },
  { alignment: { ...alignment, contribution: 2 } },
  { alignment: { ...alignment, field: 'body' } },
  { score: 0 },
])('does not invent a score from inconsistent identifier data %j', async (changes) => {
  const { user, input } = mount(() => {
    const data = enhanced()
    return Response.json({ ...data, results: [{ ...data.results[0], ...changes }] })
  })
  await user.click(button('检索诊断'))
  await user.click(button('标识符增强'))
  await user.type(input, 'checkout')
  expect((await screen.findByRole('alert')).textContent).toContain('检索模式或评分明细不一致')
  expect(screen.queryByRole('button', { name: '查看评分 #1' })).toBeNull()
})
