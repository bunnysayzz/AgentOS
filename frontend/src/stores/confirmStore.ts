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
  /** Irreversible actions: the user must type this exact phrase
      before the confirm button enables. */
  confirmPhrase?: string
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

// Convenience helper. confirmText is the label on the confirm button:
// pass it so a destructive dialog always says what it does ("Delete
// Agent") instead of falling back to the generic "Confirm" - the
// Agents page showed both labels for the same delete.
export const confirm = {
  danger: (title: string, message: string, onConfirm: () => void | Promise<void>, confirmText?: string) =>
    useConfirmStore.getState().show({ title, message, variant: 'danger', confirmText, onConfirm }),
  warning: (title: string, message: string, onConfirm: () => void | Promise<void>, confirmText?: string) =>
    useConfirmStore.getState().show({ title, message, variant: 'warning', confirmText, onConfirm }),
  info: (title: string, message: string, onConfirm: () => void | Promise<void>, confirmText?: string) =>
    useConfirmStore.getState().show({ title, message, variant: 'info', confirmText, onConfirm }),
}
