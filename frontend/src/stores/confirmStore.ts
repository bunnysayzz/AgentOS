/**
 * Confirm-dialog store (T23 F6): moved whole from
 * components/ConfirmDialog.tsx. Stores live in stores/, components
 * only render. Import the store and the `confirm` triggers from here,
 * not from the component.
 */
import { create } from 'zustand'

export interface ConfirmOptions {
  title: string
  message: string
  confirmText?: string
  cancelText?: string
  variant?: 'danger' | 'warning' | 'info'
  onConfirm: () => void | Promise<void>
  /** Runs when the dialog is dismissed without confirming (Cancel, X,
      backdrop). Lets a navigation guard reset its blocker. */
  onCancel?: () => void
}

interface ConfirmState {
  options: ConfirmOptions | null
  isOpen: boolean
  loading: boolean
  show: (options: ConfirmOptions) => void
  close: () => void
}

export const useConfirmStore = create<ConfirmState>((set) => ({
  options: null,
  isOpen: false,
  loading: false,
  show: (options) => set({ options, isOpen: true, loading: false }),
  close: () => set({ isOpen: false, options: null, loading: false }),
}))

// Convenience helper
export const confirm = {
  danger: (title: string, message: string, onConfirm: () => void | Promise<void>) =>
    useConfirmStore.getState().show({ title, message, variant: 'danger', onConfirm }),
  warning: (title: string, message: string, onConfirm: () => void | Promise<void>) =>
    useConfirmStore.getState().show({ title, message, variant: 'warning', onConfirm }),
  info: (title: string, message: string, onConfirm: () => void | Promise<void>) =>
    useConfirmStore.getState().show({ title, message, variant: 'info', onConfirm }),
}
