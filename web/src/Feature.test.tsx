import { lazy } from 'react'
import { afterEach, it, expect, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { Feature } from './Feature'
import { Dialog } from './ui'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('keeps the route and adjacent controls after a failed chunk, without fetching or reloading on its own', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const hash = '#page=compare&base=a&head=b'
  window.history.replaceState(null, '', '/' + hash)
  const open = vi.fn()
  const loader = vi.fn(async () => {
    throw new Error('untrusted detail')
  })
  const Broken = lazy(loader)
  const view = render(
    <>
      <button onClick={open}>其他页面</button>
      <Feature key="broken">
        <Broken />
      </Feature>
    </>,
  )
  const panel = await screen.findByRole('alert')
  expect(panel.textContent).toContain('此功能未能加载')
  expect(panel.textContent).not.toContain('untrusted detail')
  expect(loader).toHaveBeenCalledTimes(1)
  expect(fetch).not.toHaveBeenCalled()
  expect(window.location.hash).toBe(hash)
  fireEvent.click(screen.getByText('其他页面'))
  expect(open).toHaveBeenCalledTimes(1)
  const reload = vi.fn()
  const original = window
  vi.stubGlobal('window', Object.create(original, { location: { value: { reload } } }))
  try {
    expect(reload).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '重新加载' }))
    expect(reload).toHaveBeenCalledTimes(1)
  } finally {
    vi.unstubAllGlobals()
  }
  view.rerender(
    <Feature key="different">
      <h1>可用页面</h1>
    </Feature>,
  )
  expect(screen.getByRole('heading').textContent).toBe('可用页面')
  expect(screen.queryByRole('alert')).toBeNull()
})

it('keeps the same modal and its focused close control while the optional content loads', async () => {
  if (!HTMLDialogElement.prototype.showModal)
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
  if (!HTMLDialogElement.prototype.close)
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
  let ready!: () => void
  const wait = new Promise<void>((resolve) => {
    ready = resolve
  })
  const Late = lazy(async () => {
    await wait
    return { default: () => <p>功能就绪</p> }
  })
  const close = vi.fn()
  render(
    <Dialog title="按需功能" close={close}>
      <Feature>
        <Late />
      </Feature>
    </Dialog>,
  )
  const node = screen.getByRole('dialog')
  const button = screen.getByRole('button', { name: '关闭' })
  button.focus()
  expect(screen.getByRole('status').textContent).toContain('正在加载功能')
  await act(async () => ready())
  await screen.findByText('功能就绪')
  expect(screen.getByRole('dialog')).toBe(node)
  expect(document.activeElement).toBe(button)
  fireEvent.click(button)
  expect(close).toHaveBeenCalledTimes(1)
})
