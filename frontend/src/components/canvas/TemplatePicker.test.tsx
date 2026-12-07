import { describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import TemplatePicker from './TemplatePicker'

function renderPicker(props: { triggerType?: string; hasNodes?: boolean } = {}) {
  const onApply = vi.fn()
  const onClose = vi.fn()
  render(
    <TemplatePicker
      triggerType={props.triggerType ?? 'manual'}
      hasNodes={props.hasNodes ?? false}
      onApply={onApply}
      onClose={onClose}
    />,
  )
  return { onApply, onClose }
}

describe('TemplatePicker', () => {
  it('lists all three templates with their trigger badges', () => {
    renderPicker()
    expect(screen.getByTestId('template-manager-intake')).toBeInTheDocument()
    expect(screen.getByTestId('template-research-and-write')).toBeInTheDocument()
    expect(screen.getByTestId('template-support-triage')).toBeInTheDocument()
    expect(screen.getByText('Manager intake')).toBeInTheDocument()
  })

  it('warns when the template trigger differs from the workflow trigger', () => {
    renderPicker({ triggerType: 'manual' })
    fireEvent.click(screen.getByTestId('template-manager-intake'))
    expect(screen.getByTestId('template-trigger-warning')).toBeInTheDocument()
    expect(screen.getByTestId('template-trigger-warning')).toHaveTextContent('form trigger')
  })

  it('does not warn when the trigger already matches', () => {
    renderPicker({ triggerType: 'form' })
    fireEvent.click(screen.getByTestId('template-manager-intake'))
    expect(screen.queryByTestId('template-trigger-warning')).not.toBeInTheDocument()
  })

  it('warns about replacing a non-empty canvas', () => {
    renderPicker({ hasNodes: true })
    fireEvent.click(screen.getByTestId('template-support-triage'))
    expect(screen.getByTestId('template-replace-warning')).toBeInTheDocument()
    expect(screen.getByTestId('template-apply')).toHaveTextContent('Replace canvas')
  })

  it('apply is disabled until a template is picked, then calls onApply', () => {
    const { onApply } = renderPicker()
    expect(screen.getByTestId('template-apply')).toBeDisabled()
    fireEvent.click(screen.getByTestId('template-support-triage'))
    fireEvent.click(screen.getByTestId('template-apply'))
    expect(onApply).toHaveBeenCalledTimes(1)
    expect(onApply.mock.calls[0][0].id).toBe('support-triage')
  })
})
