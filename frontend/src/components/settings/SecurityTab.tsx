import { useState } from 'react'
import { useQuery, useMutation } from '@tanstack/react-query'
import { toast } from '@/stores/toastStore'
import { changeFirebasePassword, firebaseHasPasswordProvider } from '@/services/firebase'
import { fetchSetupStatus } from '@/services/demo'
import { passwordMinLength } from '@/utils/setupFlags'
import { apiErrorMessage, errorCode } from '@/types/api'
import { KeyIcon } from '@/components/Icons'
import PasswordForm from '@/components/profile/PasswordForm'
import TwoFactorSection from '@/components/TwoFactorSection'
import { keys } from '@/api/keys'

/** Settings, Security tab: password change + two-factor auth. Moved
 * whole from the old Profile page. */
export default function SecurityTab() {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [showNewPassword, setShowNewPassword] = useState(false)

  // A Google-only (or SSO-only) account has no password credential, so
  // the change form could never work for it. Read once on mount; null
  // means unknown (no Firebase user yet), which fails open to the form.
  const [hasPasswordProvider] = useState<boolean | null>(() => firebaseHasPasswordProvider())

  // Minimum password length from Admin Settings (default 8, Firebase floor 6).
  const { data: setupStatus } = useQuery({
    queryKey: keys.setupStatus,
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const minPasswordLength = passwordMinLength(setupStatus)

  // Change password - handled by Firebase Auth, not the backend
  const passwordMutation = useMutation({
    mutationFn: (data: { current_password: string; new_password: string }) =>
      changeFirebasePassword(data.current_password, data.new_password),
    onSuccess: () => {
      toast.success('Password changed', 'Your password has been updated. Use it next time you sign in.')
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
    },
    onError: (err: unknown) => {
      const code: string = errorCode(err)
      if (code.includes('wrong-password') || code.includes('invalid-credential')) {
        toast.error('Password change failed', 'Current password is incorrect.')
      } else if (code.includes('weak-password')) {
        toast.error('Password change failed', `New password is too weak. Use at least ${minPasswordLength} characters.`)
      } else {
        toast.error('Password change failed', apiErrorMessage(err, 'Could not change password'))
      }
    },
  })

  const handlePasswordSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (newPassword !== confirmPassword) {
      toast.error('Passwords do not match', 'Please make sure both passwords match.')
      return
    }
    if (newPassword.length < minPasswordLength) {
      toast.error('Password too short', `Password must be at least ${minPasswordLength} characters.`)
      return
    }
    passwordMutation.mutate({ current_password: currentPassword, new_password: newPassword })
  }

  return (
    <div className="space-y-8">
      {hasPasswordProvider === false ? (
        <div className="glass-panel p-6 space-y-5">
          <div className="flex items-center gap-3 pb-4 border-b border-surface-700/30">
            <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-center justify-center">
              <KeyIcon size={20} className="text-amber-400" />
            </div>
            <div>
              <h2 className="text-lg font-semibold text-surface-100">Password</h2>
              <p className="text-xs text-surface-500">Update your account password (managed by Firebase)</p>
            </div>
          </div>
          <p className="text-sm text-surface-300">
            You signed in with Google or another external provider, so this account
            has no password stored here to change. To change how you sign in,
            update your password with that provider instead.
          </p>
        </div>
      ) : (
        <PasswordForm
          currentPassword={currentPassword}
          newPassword={newPassword}
          confirmPassword={confirmPassword}
          onCurrentPasswordChange={setCurrentPassword}
          onNewPasswordChange={setNewPassword}
          onConfirmPasswordChange={setConfirmPassword}
          showPassword={showPassword}
          showNewPassword={showNewPassword}
          onToggleShowPassword={() => setShowPassword(!showPassword)}
          onToggleShowNewPassword={() => setShowNewPassword(!showNewPassword)}
          pending={passwordMutation.isPending}
          onSubmit={handlePasswordSubmit}
          minPasswordLength={minPasswordLength}
        />
      )}

      <TwoFactorSection />
    </div>
  )
}
