import { describe, expect, it } from 'vitest'
import { confirm, useConfirmStore } from './confirmStore'

describe('confirm store', () => {
  it('shows a danger confirm and closes it', () => {
    const onConfirm = () => {}
    confirm.danger('Delete workspace?', 'This cannot be undone.', onConfirm)
    const state = useConfirmStore.getState()
    expect(state.isOpen).toBe(true)
    expect(state.options?.title).toBe('Delete workspace?')
    expect(state.options?.variant).toBe('danger')
    expect(state.options?.onConfirm).toBe(onConfirm)

    useConfirmStore.getState().close()
    expect(useConfirmStore.getState().isOpen).toBe(false)
    expect(useConfirmStore.getState().options).toBeNull()
  })

  it('warning and info variants set their variant', () => {
    confirm.warning('Are you sure?', 'Check first.', () => {})
    expect(useConfirmStore.getState().options?.variant).toBe('warning')
    confirm.info('Heads up', 'Just so you know.', () => {})
    expect(useConfirmStore.getState().options?.variant).toBe('info')
    useConfirmStore.getState().close()
  })

  it('close resets the loading flag', () => {
    confirm.danger('Delete?', 'Sure?', () => {})
    useConfirmStore.setState({ loading: true })
    useConfirmStore.getState().close()
    expect(useConfirmStore.getState().loading).toBe(false)
  })
})
