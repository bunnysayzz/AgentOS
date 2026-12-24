import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Panel from './Panel'
import CreateModal from './CreateModal'
import { overlayStackSize } from '@/hooks/useOverlay'

describe('Panel shell', () => {
  beforeEach(() => {
    document.body.style.overflow = ''
    document.body.style.overscrollBehavior = ''
  })

  it('Escape closes only the top panel in a stack', async () => {
    const user = userEvent.setup()
    const closeBottom = vi.fn()
    const closeTop = vi.fn()
    render(
      <>
        <Panel variant="modal" title="Bottom" onClose={closeBottom}>
          <button>bottom action</button>
        </Panel>
        <Panel variant="alert" title="Top" onClose={closeTop} header={<p>Top</p>}>
          <button data-safe-action>safe</button>
        </Panel>
      </>,
    )
    await user.keyboard('{Escape}')
    expect(closeTop).toHaveBeenCalledTimes(1)
    expect(closeBottom).not.toHaveBeenCalled()
  })

  it('refuses a third stacked panel and closes it through its onClose', () => {
    const closeThird = vi.fn()
    render(
      <>
        <Panel variant="modal" title="One" onClose={() => {}}>
          <button>one</button>
        </Panel>
        <Panel variant="modal" title="Two" onClose={() => {}}>
          <button>two</button>
        </Panel>
        <Panel variant="modal" title="Three" onClose={closeThird}>
          <button>three</button>
        </Panel>
      </>,
    )
    expect(screen.getAllByRole('dialog')).toHaveLength(2)
    expect(closeThird).toHaveBeenCalledTimes(1)
    expect(overlayStackSize()).toBe(2)
  })

  it('traps Tab inside the panel and returns focus to the trigger on close', async () => {
    const user = userEvent.setup()
    function Harness() {
      const [open, setOpen] = useState(false)
      return (
        <>
          <button onClick={() => setOpen(true)}>open panel</button>
          {open && (
            <Panel variant="modal" title="Trap" onClose={() => setOpen(false)}>
              <input aria-label="first field" />
              <button>last action</button>
            </Panel>
          )}
        </>
      )
    }
    render(<Harness />)
    const trigger = screen.getByRole('button', { name: 'open panel' })
    await user.click(trigger)
    // Modal initial focus: first field.
    expect(screen.getByLabelText('first field')).toHaveFocus()
    await user.tab()
    expect(screen.getByRole('button', { name: 'last action' })).toHaveFocus()
    // Next tab wraps to the first focusable in the panel (close button
    // sits in the header, before the body fields).
    await user.tab()
    expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus()
    await user.tab({ shift: true })
    expect(screen.getByRole('button', { name: 'last action' })).toHaveFocus()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(trigger).toHaveFocus()
  })

  it('scroll lock is refcounted and restores the exact prior values', () => {
    document.body.style.overflow = 'auto'
    const first = render(
      <Panel variant="drawer" title="Drawer" onClose={() => {}}>
        <button>x</button>
      </Panel>,
    )
    expect(document.body.style.overflow).toBe('hidden')
    expect(document.body.style.overscrollBehavior).toBe('none')
    const second = render(
      <Panel variant="alert" onClose={() => {}} header={<p>Alert</p>} ariaLabel="Alert">
        <button data-safe-action>safe</button>
      </Panel>,
    )
    first.unmount()
    expect(document.body.style.overflow).toBe('hidden')
    second.unmount()
    expect(document.body.style.overflow).toBe('auto')
    expect(document.body.style.overscrollBehavior).toBe('')
    expect(overlayStackSize()).toBe(0)
  })

  it('alert ignores backdrop clicks; modal backdrop dismisses', async () => {
    const user = userEvent.setup()
    const closeAlert = vi.fn()
    const { container, unmount } = render(
      <Panel variant="alert" onClose={closeAlert} header={<p>Alert</p>} ariaLabel="Alert">
        <button data-safe-action>safe</button>
      </Panel>,
    )
    await user.click(container.firstElementChild as HTMLElement)
    expect(closeAlert).not.toHaveBeenCalled()
    unmount()

    const closeModal = vi.fn()
    const modal = render(
      <Panel variant="modal" title="Modal" onClose={closeModal}>
        <button>x</button>
      </Panel>,
    )
    await user.click(modal.container.firstElementChild as HTMLElement)
    expect(closeModal).toHaveBeenCalledTimes(1)
  })

  it('dirty panel asks before discarding; keep editing stays, discard closes', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    render(
      <Panel variant="modal" title="Edit" onClose={onClose} isDirty>
        <input aria-label="name" defaultValue="changed" />
      </Panel>,
    )
    await user.keyboard('{Escape}')
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Keep editing' })).toHaveFocus()
    await user.click(screen.getByRole('button', { name: 'Keep editing' }))
    expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument()
    expect(screen.getByLabelText('name')).toHaveFocus()

    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: 'Discard' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('loading panel refuses Escape, backdrop and close button', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    const { container } = render(
      <Panel variant="modal" title="Saving" onClose={onClose} loading>
        <button>x</button>
      </Panel>,
    )
    await user.keyboard('{Escape}')
    await user.click(container.firstElementChild as HTMLElement)
    expect(screen.getByRole('button', { name: 'Close' })).toBeDisabled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('header and footer sit outside the scrolling body; phone sheet classes present', () => {
    render(
      <CreateModal
        title="Create thing"
        onClose={() => {}}
        footer={<button>Create</button>}
      >
        <p>body content</p>
      </CreateModal>,
    )
    const body = screen.getByTestId('panel-body')
    expect(body.className).toContain('overflow-y-auto')
    expect(body.className).toContain('overscroll-contain')
    expect(body).toHaveTextContent('body content')
    expect(body).not.toContainElement(screen.getByRole('button', { name: 'Create' }))
    expect(body).not.toContainElement(screen.getByRole('heading', { name: 'Create thing' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog.className).toContain('max-h-[92dvh]')
    expect(dialog.className).toContain('rounded-t-2xl')
    expect(screen.getByTestId('panel-grab-handle')).toBeInTheDocument()
  })

  it('drawer is a right panel on desktop and full-width sheet on phone', () => {
    render(
      <Panel variant="drawer" title="Record" onClose={() => {}}>
        <button>x</button>
      </Panel>,
    )
    const dialog = screen.getByRole('dialog')
    expect(dialog.className).toContain('sm:w-[480px]')
    expect(dialog.className).toContain('h-[92dvh]')
    expect(dialog.className).toContain('sm:h-[100dvh]')
  })
})
