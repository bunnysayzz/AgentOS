import { EyeIcon, EyeOffIcon, KeyIcon } from '@/components/Icons'

interface PasswordFormProps {
  currentPassword: string
  newPassword: string
  confirmPassword: string
  onCurrentPasswordChange: (value: string) => void
  onNewPasswordChange: (value: string) => void
  onConfirmPasswordChange: (value: string) => void
  showPassword: boolean
  showNewPassword: boolean
  onToggleShowPassword: () => void
  onToggleShowNewPassword: () => void
  pending: boolean
  onSubmit: (e: React.FormEvent) => void
  minPasswordLength?: number
}

/** Password section - handled by Firebase Auth, not the backend. */
export default function PasswordForm({
  currentPassword, newPassword, confirmPassword,
  onCurrentPasswordChange, onNewPasswordChange, onConfirmPasswordChange,
  showPassword, showNewPassword, onToggleShowPassword, onToggleShowNewPassword,
  pending, onSubmit, minPasswordLength = 8,
}: PasswordFormProps) {
  return (
    <form onSubmit={onSubmit} className="glass-panel p-6 space-y-5">
      <div className="flex items-center gap-3 pb-4 border-b border-surface-700/30">
        <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-center justify-center">
          <KeyIcon size={20} className="text-amber-400" />
        </div>
        <div>
          <h2 className="text-lg font-semibold text-surface-100">Password</h2>
          <p className="text-xs text-surface-500">Update your account password (managed by Firebase)</p>
        </div>
      </div>

      {/* Current Password */}
      <div>
        <label className="block text-sm font-medium text-surface-300 mb-1.5">Current Password</label>
        <div className="relative">
          <input
            type={showPassword ? 'text' : 'password'}
            value={currentPassword}
            onChange={(e) => onCurrentPasswordChange(e.target.value)}
            placeholder="Enter current password"
            className="input-field pr-10"
            required
          />
          <button
            type="button"
            onClick={onToggleShowPassword} aria-label="Show or hide password"
            className="absolute right-3 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300"
          >
            {showPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
          </button>
        </div>
      </div>

      {/* New Password */}
      <div>
        <label className="block text-sm font-medium text-surface-300 mb-1.5">New Password</label>
        <div className="relative">
          <input
            type={showNewPassword ? 'text' : 'password'}
            value={newPassword}
            onChange={(e) => onNewPasswordChange(e.target.value)}
            placeholder={`At least ${minPasswordLength} characters`}
            className="input-field pr-10"
            required
            minLength={minPasswordLength}
          />
          <button
            type="button"
            onClick={onToggleShowNewPassword} aria-label="Show or hide new password"
            className="absolute right-3 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300"
          >
            {showNewPassword ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
          </button>
        </div>
      </div>

      {/* Confirm Password */}
      <div>
        <label className="block text-sm font-medium text-surface-300 mb-1.5">Confirm New Password</label>
        <input
          type="password"
          value={confirmPassword}
          onChange={(e) => onConfirmPasswordChange(e.target.value)}
          placeholder="Re-enter new password"
          className="input-field"
          required
        />
        {confirmPassword && newPassword !== confirmPassword && (
          <p className="text-xs text-red-400 mt-1">Passwords do not match</p>
        )}
      </div>

      <div className="pt-2">
        <button
          type="submit"
          disabled={pending || !currentPassword || !newPassword || !confirmPassword}
          className="btn-primary flex items-center gap-2"
        >
          <KeyIcon size={16} />
          {pending ? 'Changing...' : 'Change Password'}
        </button>
      </div>
    </form>
  )
}
