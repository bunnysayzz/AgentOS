import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ConfirmDialog from './ConfirmDialog'
import { useConfirmStore } from '@/stores/confirmStore'

describe('ConfirmDialog (alert panel)', () => {
  beforeEach(() => {
    useConfirmStore.setState({ options: null, isOpen: false, loading: false })
    document.body.style.overflow = ''
  })

  it('focus lands on the safe action, backdrop never dismisses, Escape cancels', async () => {
    const user = userEvent.setup()
    const onCancel = vi.fn()
    useConfirmStore.getState().show({
      title: 'Delete agent?',
      message: 'This removes the agent.',
      confirmText: 'Delete Agent',
      variant: 'danger',
      onConfirm: vi.fn(),
      onCancel,
    })
    const { container } = render(<ConfirmDialog />)
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await user.click(container.firstElementChild as HTMLElement)
    expect(onCancel).not.toHaveBeenCalled()
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('loading locks every close path while the action runs', async () => {
    const user = userEvent.setup()
    let release: () => void = () => {}
    const onConfirm = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          release = resolve
        }),
    )
    const onCancel = vi.fn()
    useConfirmStore.getState().show({
      title: 'Delete agent?',
      message: 'This removes the agent.',
      confirmText: 'Delete Agent',
      onConfirm,
      onCancel,
    })
    render(<ConfirmDialog />)
    await user.click(screen.getByRole('button', { name: 'Delete Agent' }))
    expect(screen.getByText('Processing...')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(onCancel).not.toHaveBeenCalled()
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    release()
    // Dialog closed after confirm settled.
    await vi.waitFor(() =>
      expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument(),
    )
  })

  it('type-to-confirm gates irreversible actions', async () => {
    const user = userEvent.setup()
    const onConfirm = vi.fn()
    useConfirmStore.getState().show({
      title: 'Delete workspace?',
      message: 'Everything in it goes.',
      confirmText: 'Delete Workspace',
      confirmPhrase: 'DELETE',
      onConfirm,
    })
    render(<ConfirmDialog />)
    const confirmButton = screen.getByRole('button', { name: 'Delete Workspace' })
    expect(confirmButton).toBeDisabled()
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'delete')
    expect(confirmButton).toBeDisabled()
    await user.clear(screen.getByLabelText('Type DELETE to confirm'))
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    expect(confirmButton).toBeEnabled()
    await user.click(confirmButton)
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })
})
