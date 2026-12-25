import { act, cleanup, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { App } from './App'
import type { Repo, Session } from './api'

const identity: Session = {
  actor: 'Alex',
  role: 'developer',
  demo: true,
  workspace: 'Studio',
  remote_enabled: false,
  verification_enabled: false,
  model: null,
}
const repositories: Repo[] = ['shop', 'billing'].map((id) => ({
  id,
  name: 'orbit-' + id,
  revision: '12345678',
  sample: true,
  created_at: '2026-01-01T00:00:00Z',
  files: [],
  symbols: 0,
  edges: [],
}))
const proto = HTMLDialogElement.prototype
const { showModal, close } = proto
const button = (name: string) => screen.getByRole('button', { name })
const route = '/#repo=shop&page=tasks'

beforeEach(() => {
  window.history.replaceState(null, '', route)
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (init.method && init.method !== 'GET') throw Error('unexpected write')
    if (path === '/api/session') return Response.json(identity)
    if (path === '/api/repos') return Response.json(repositories)
    if (path === '/api/tasks') return Response.json([])
    throw Error(path)
  })
})
afterEach(() => {
  cleanup()
  proto.showModal = showModal
  proto.close = close
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function workspace(mobile = true) {
  const user = userEvent.setup()
  const breakpoint = Object.assign(new EventTarget(), { matches: mobile })
  vi.stubGlobal('matchMedia', () => breakpoint)

  // Model just the two outcomes of native dismissal: either a connected
  // element receives focus, or the original control is hidden after resize.
  const openers: Element[] = []
  const native = { restore: true }
  proto.showModal = function () {
    openers.push(document.activeElement!)
    this.open = true
    this.querySelector<HTMLElement>('button[aria-label="关闭"]')?.focus()
  }
  proto.close = function () {
    this.open = false
    const old = openers.at(-1)
    if (native.restore && old instanceof HTMLElement) old.focus()
    else if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
  }
  render(<App />)
  const crumb = await screen.findByRole('button', { name: 'orbit-shop' })
  const toggle = button('切换侧栏')
  async function enter(name: string) {
    button(name).focus()
    await user.keyboard('{Enter}')
  }
  async function drawer() {
    await enter('切换侧栏')
    expect(document.activeElement).toBe(button('关闭菜单'))
  }
  function resize(matches: boolean) {
    breakpoint.matches = matches
    act(() => {
      breakpoint.dispatchEvent(new Event('change'))
    })
  }
  return { user, drawer, enter, openers, toggle, crumb, native, resize }
}

it('finishes mobile drawer focus cleanup before a new modal owns the keyboard', async () => {
  const { drawer, enter, native, toggle } = await workspace()
  await drawer()
  // jsdom has no layout. Observe the handoff order, not which controls
  // the browser would consider visible in the now-collapsed sidebar.
  const dialogVisible: boolean[] = []
  toggle.addEventListener('focus', () => dialogVisible.push(!!document.querySelector('dialog[open]')))
  await enter('使用指南')
  expect(dialogVisible).toEqual([false])
  expect(document.activeElement).toBe(button('关闭'))
  expect(screen.queryByRole('button', { name: '收起菜单' })).toBeNull()
  native.restore = false
  await enter('关闭')
  expect(document.activeElement).toBe(toggle)
})

it('recovers lost focus on same-route dismissal after crossing to a narrow viewport', async () => {
  const { enter, openers, toggle, native, resize } = await workspace(false)
  await enter('使用指南')
  expect(openers).toEqual([button('使用指南')])
  resize(true)
  native.restore = false
  await enter('关闭')
  expect(window.location.hash).toBe(route.slice(1))
  expect(document.activeElement).toBe(toggle)
})

it('keeps another valid native focus target on explicit dismissal', async () => {
  const { user, crumb, toggle } = await workspace()
  const redirect = vi.spyOn(toggle, 'focus')
  await user.click(crumb)
  await user.click(button('关闭'))
  expect(document.activeElement).toBe(crumb)
  expect(redirect).not.toHaveBeenCalled()
})

it('does not reclaim focus when switching repositories closes the picker and navigates', async () => {
  const { user, drawer, enter, native, toggle } = await workspace()
  await drawer()
  await enter('切换仓库')
  const redirect = vi.spyOn(toggle, 'focus')
  native.restore = false
  const picker = within(screen.getByRole('dialog', { name: '切换仓库' }))
  await user.click(picker.getByRole('button', { name: /orbit-billing/ }))
  await screen.findByRole('button', { name: 'orbit-billing' })
  expect(window.location.hash).toContain('repo=billing')
  expect(redirect).not.toHaveBeenCalled()
})

it('does not grab focus while another open dialog owns it', async () => {
  const { enter, toggle, native } = await workspace(false)
  await enter('使用指南')
  const redirect = vi.spyOn(toggle, 'focus')
  const layer = render(<dialog open aria-label="并行窗口" />)
  native.restore = false
  await enter('关闭')
  expect(screen.getByRole('dialog', { name: '并行窗口' })).toBeTruthy()
  expect(redirect).not.toHaveBeenCalled()
  layer.unmount()
  expect(redirect).not.toHaveBeenCalled()
})
