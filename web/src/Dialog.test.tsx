import { StrictMode, useState } from 'react'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Dialog } from './ui'

const proto = HTMLDialogElement.prototype
const nativeShow = proto.showModal
const nativeClose = proto.close
const openers = new WeakMap<HTMLDialogElement, Element | null>()
const closeStates: boolean[] = []

// jsdom doesn't implement the modal top layer. Observe the relevant browser
// contract: removing a node first loses the native return-focus opportunity.
beforeEach(() => {
  closeStates.length = 0
  proto.showModal = function () {
    if (this.open || !this.isConnected) throw Error('invalid showModal lifecycle')
    openers.set(this, document.activeElement)
    this.open = true
    this.querySelector<HTMLButtonElement>('button:enabled')?.focus()
  }
  proto.close = function () {
    closeStates.push(this.isConnected)
    const opener = openers.get(this)
    const inside = this.contains(document.activeElement)
    this.open = false
    if (this.isConnected && inside && opener instanceof HTMLElement && opener.isConnected) opener.focus()
    openers.delete(this)
  }
})
afterEach(() => {
  cleanup()
  proto.showModal = nativeShow
  proto.close = nativeClose
})

function Fixture({ loading = false, busy = false }: { loading?: boolean; busy?: boolean }) {
  const [visible, toggle] = useState(false)
  const [detail, inspect] = useState(false)
  const close = () => toggle(false)
  return (
    <>
      <button onClick={() => toggle(true)}>调整范围新建</button>
      {visible && (
        <Dialog key={loading ? 'loader' : 'composer'} title="调整范围新建" close={close} busy={busy}>
          {loading ? (
            <p>核对中</p>
          ) : (
            <>
              <button disabled={busy} onClick={() => inspect(true)}>
                查看详情
              </button>
              <button disabled={busy} onClick={close}>
                取消
              </button>
            </>
          )}
        </Dialog>
      )}
      {detail && (
        <Dialog title="详情" close={() => inspect(false)}>
          范围
        </Dialog>
      )}
    </>
  )
}
const button = (name: string) => screen.getByRole('button', { name })
const cancel = () =>
  fireEvent(
    screen.getByRole('dialog', { name: '调整范围新建' }),
    new Event('cancel', { cancelable: true }),
  )

it.each(['Escape', '关闭', '取消', '背景'])(
  'closes before disconnection via %s after loading replaces a dialog in StrictMode',
  async (action) => {
    const user = userEvent.setup()
    const page = render(
      <StrictMode>
        <Fixture loading />
      </StrictMode>,
    )
    const entry = button('调整范围新建')
    entry.focus()
    await user.keyboard('{Enter}')
    const loading = screen.getByRole('dialog')
    expect(loading.contains(document.activeElement)).toBe(true)
    page.rerender(
      <StrictMode>
        <Fixture />
      </StrictMode>,
    )
    const composer = screen.getByRole('dialog')
    expect(composer).not.toBe(loading)
    expect(composer.contains(document.activeElement)).toBe(true)
    if (action === 'Escape') expect(cancel()).toBe(false)
    else if (action === '背景') fireEvent.click(composer)
    else await user.click(button(action))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(closeStates.length).toBeGreaterThanOrEqual(2)
    expect(closeStates.every(Boolean)).toBe(true)
    expect(document.activeElement).toBe(entry)
  },
)

it('returns focus to the current layer without stealing from its opener', async () => {
  const user = userEvent.setup()
  render(<Fixture />)
  const entry = button('调整范围新建')
  await user.click(entry)
  const details = button('查看详情')
  await user.click(details)
  const top = screen.getByRole('dialog', { name: '详情' })
  await user.click(within(top).getByRole('button', { name: '关闭' }))
  expect(document.activeElement).toBe(details)
  cancel()
  expect(document.activeElement).toBe(entry)
})

it('keeps the dialog open while busy and prevents native cancel', async () => {
  const page = render(<Fixture busy />)
  fireEvent.click(button('调整范围新建'))
  const dialog = screen.getByRole('dialog')
  expect(cancel()).toBe(false)
  fireEvent.click(dialog)
  fireEvent.click(button('关闭'))
  expect(screen.getByRole('dialog')).toBe(dialog)
  expect(closeStates).toEqual([])
  page.rerender(<Fixture />)
  cancel()
  expect(closeStates).toEqual([true])
})

it('does not schedule a refocus over a new route', async () => {
  const user = userEvent.setup()
  const page = render(<Fixture />)
  await user.click(button('调整范围新建'))
  page.rerender(<button autoFocus>新页面</button>)
  await Promise.resolve()
  expect(document.activeElement).toBe(button('新页面'))
  expect(closeStates).toEqual([true])
})
