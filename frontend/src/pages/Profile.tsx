import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { useAuthStore } from '@/stores/authStore'
import { toast } from '@/components/Toast'
import { SkeletonPage } from '@/components/Skeleton'
import PageHeader from '@/components/PageHeader'
import { uploadAvatar, changeFirebasePassword, firebaseAuth, resendVerificationEmail, reloadFirebaseUser, firebaseSignOut, deleteAvatar } from '@/services/firebase'
import { fetchSetupStatus } from '@/services/demo'
import { passwordMinLength } from '@/utils/setupFlags'
import { confirm } from '@/components/ConfirmDialog'
import { apiErrorMessage, errorCode } from '@/types/api'
import ProfileForm from '@/components/profile/ProfileForm'
import PasswordForm from '@/components/profile/PasswordForm'
import DangerZone from '@/components/profile/DangerZone'
import TwoFactorSection from '@/components/TwoFactorSection'
import type { UserProfile } from '@/components/profile/types'

export default function Profile() {
  const qc = useQueryClient()
  const setUser = useAuthStore((s) => s.setUser)
  // Optimistic identity from the auth store (set at login from Firebase
  // claims - includes the Google photo/name). Used as an immediate fallback
  // while /users/me loads, and when it errors.
  const storeUser = useAuthStore((s) => s.user)

  // Profile form
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [avatarUrl, setAvatarUrl] = useState('')
  const [avatarUploading, setAvatarUploading] = useState(false)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  // Note: email is intentionally NOT editable here. It's owned by Firebase
  // Auth (single source of truth) - changing the Firestore doc without the
  // ID token would desync them and auto-create a duplicate account on login.

  // Password form
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [showNewPassword, setShowNewPassword] = useState(false)
  // Live email-verification state (Firebase is the source of truth; the
  // backend snapshot refreshes on next login).
  const [liveVerified, setLiveVerified] = useState<boolean | null>(null)
  const [verifyBusy, setVerifyBusy] = useState(false)
  const [verifyMessage, setVerifyMessage] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)

  const { data: profile, isLoading, isError, refetch, isFetching } = useQuery({
    queryKey: ['profile'],
    queryFn: () => api.get<UserProfile>('/users/me').then((r) => r.data),
    retry: 1,
  })

  // Minimum password length from Admin Settings (default 8, Firebase floor 6).
  const { data: setupStatus } = useQuery({
    queryKey: ['setup-status'],
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const minPasswordLength = passwordMinLength(setupStatus)

  // Fallback profile assembled from the auth store (kept in sync on login
  // and after profile saves), so the page is never blank even if the API
  // temporarily fails.
  const fallbackProfile: UserProfile | undefined = profile ?? (storeUser
    ? {
        id: storeUser.id,
        email: storeUser.email,
        username: storeUser.username,
        full_name: storeUser.fullName || null,
        avatar_url: storeUser.avatarUrl || null,
        is_active: true,
        is_superuser: !!storeUser.isSuperuser,
        is_verified: true,
        last_login_at: null,
        created_at: '',
        updated_at: null,
      }
    : undefined)
  const display = fallbackProfile

  // Live verification status: prefer Firebase's real-time state (kept fresh
  // by the Refresh button), fall back to the backend snapshot.
  useEffect(() => {
    const u = firebaseAuth?.currentUser
    setLiveVerified(u ? u.emailVerified : null)
  }, [])
  const isVerified = liveVerified ?? (firebaseAuth?.currentUser ? firebaseAuth.currentUser.emailVerified : undefined) ?? display?.is_verified

  useEffect(() => {
    if (display) {
      setFullName(display.full_name || '')
      setEmail(display.email)
      setAvatarUrl(display.avatar_url || '')
    }
  }, [display?.id, display?.full_name, display?.email, display?.avatar_url])

  const handleImageUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    if (file.size > 5 * 1024 * 1024) {
      toast.error('File too large', 'Please select an image smaller than 5MB.')
      return
    }
    // Preview locally first, upload to Firebase Storage on save
    const reader = new FileReader()
    reader.onloadend = () => {
      if (typeof reader.result === 'string') {
        setAvatarUrl(reader.result)
        setSelectedFile(file)
        toast.success('Image selected', 'Click Save Changes to upload your new profile picture.')
      }
    }
    reader.readAsDataURL(file)
  }

  // Update profile
  const updateMutation = useMutation({
    mutationFn: async (data: { full_name?: string; email?: string; avatar_url?: string }) => {
      // If a new avatar was picked, upload it to Firebase Storage first and
      // persist the resulting download URL (not a base64 blob).
      let payload = data
      if (selectedFile) {
        setAvatarUploading(true)
        try {
          const url = await uploadAvatar(selectedFile)
          payload = { ...data, avatar_url: url }
        } finally {
          setAvatarUploading(false)
        }
      }
      return api.patch(`/users/${display?.id}`, payload)
    },
    onSuccess: (res) => {
      const u = res.data
      setSelectedFile(null)
      setUser({ id: u.id, email: u.email, username: u.username, fullName: u.full_name, avatarUrl: u.avatar_url })
      toast.success('Profile updated', 'Your profile has been saved.')
      qc.invalidateQueries({ queryKey: ['profile'] })
    },
    onError: (err: unknown) => {
      toast.error('Update failed', apiErrorMessage(err, 'Could not update profile'))
    },
  })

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

  const handleProfileSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    updateMutation.mutate({
      full_name: fullName || undefined,
      email: email !== profile?.email ? email : undefined,
      avatar_url: avatarUrl || undefined,
    })
  }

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

  // Email verification actions (Firebase owns verification, not the backend)
  const handleResendVerification = async () => {
    setVerifyMessage(null)
    setVerifyBusy(true)
    try {
      await resendVerificationEmail()
      setVerifyMessage({ kind: 'success', text: 'Verification email sent. Check your inbox (and spam).' })
    } catch (err: unknown) {
      setVerifyMessage({ kind: 'error', text: apiErrorMessage(err, 'Could not send the verification email.') })
    } finally {
      setVerifyBusy(false)
    }
  }

  const handleRefreshVerification = async () => {
    setVerifyMessage(null)
    setVerifyBusy(true)
    try {
      const u = await reloadFirebaseUser()
      if (u) setLiveVerified(u.emailVerified)
      setVerifyMessage({ kind: 'success', text: 'Verification status refreshed.' })
      qc.invalidateQueries({ queryKey: ['profile'] })
    } catch {
      setVerifyMessage({ kind: 'error', text: 'Could not refresh verification status.' })
    } finally {
      setVerifyBusy(false)
    }
  }

  // Danger Zone - export / delete (GDPR)
  const [exporting, setExporting] = useState(false)
  const [deleting, setDeleting] = useState(false)

  const handleExportData = async () => {
    setExporting(true)
    try {
      const res = await api.get('/users/me/export', { responseType: 'blob' })
      const blob = new Blob([res.data], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `agentos-export-${display?.id ?? 'me'}.json`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      toast.success('Export ready', 'Your data has been downloaded.')
    } catch (err: unknown) {
      toast.error('Export failed', apiErrorMessage(err, 'Could not export your data.'))
    } finally {
      setExporting(false)
    }
  }

  const handleDeleteAccount = () => {
    confirm.danger(
      'Delete your account?',
      'This permanently deletes your profile, the workspaces you own, and everything in them. This cannot be undone.',
      async () => {
        setDeleting(true)
        try {
          await api.delete('/users/me')
          // Best-effort cleanup of the avatar file in Firebase Storage.
          await deleteAvatar()
          toast.success('Account deleted', 'Your account and data have been permanently removed.')
          // Sign out of Firebase + clear local state, then land on the login page.
          await firebaseSignOut(firebaseAuth)
          window.location.href = '/login'
        } catch (err: unknown) {
          setDeleting(false)
          toast.error('Delete failed', apiErrorMessage(err, 'Could not delete your account.'))
        }
      },
    )
  }

  if (isLoading && !storeUser) return <SkeletonPage />

  return (
    <div className="max-w-2xl mx-auto space-y-8">
      <PageHeader title="Settings" subtitle="Manage your profile and account settings" />

      <ProfileForm
        display={display}
        fullName={fullName}
        onFullNameChange={setFullName}
        email={email}
        avatarUrl={avatarUrl}
        avatarUploading={avatarUploading}
        onImageUpload={handleImageUpload}
        isVerified={isVerified}
        verifyBusy={verifyBusy}
        verifyMessage={verifyMessage}
        onResendVerification={() => { void handleResendVerification() }}
        onRefreshVerification={() => { void handleRefreshVerification() }}
        fetchError={isError}
        retrying={isFetching}
        onRetry={() => { void refetch() }}
        savePending={updateMutation.isPending}
        onSubmit={handleProfileSubmit}
      />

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

      <TwoFactorSection />

      <DangerZone
        accountId={display?.id}
        exporting={exporting}
        deleting={deleting}
        onExport={() => { void handleExportData() }}
        onDelete={handleDeleteAccount}
      />
    </div>
  )
}
