import { useState, useEffect } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { useProfile } from '@/api/profile'
import { useAuthStore } from '@/stores/authStore'
import { toast } from '@/stores/toastStore'
import { SkeletonPage } from '@/components/Skeleton'
import { uploadAvatar, firebaseAuth, resendVerificationEmail, reloadFirebaseUser, firebaseSignOut, deleteAvatar } from '@/services/firebase'
import { confirm } from '@/stores/confirmStore'
import { apiErrorMessage } from '@/types/api'
import { describeFailure } from '@/utils/apiError'
import ProfileForm from '@/components/profile/ProfileForm'
import DangerZone from '@/components/profile/DangerZone'
import type { UserProfile } from '@/components/profile/types'
import { keys } from '@/api/keys'

/** Settings, Profile tab: name, email, avatar, verification, plus the
 * Danger Zone (export / delete). Moved whole from the old Profile page;
 * the password form and 2FA live in the Security tab now. */
export default function ProfileTab() {
  const qc = useQueryClient()
  const setUser = useAuthStore((s) => s.setUser)
  // Optimistic identity from the auth store (set at login from Firebase
  // claims - includes the Google photo/name). Used as an immediate fallback
  // while /users/me loads, and when it errors.
  const storeUser = useAuthStore((s) => s.user)

  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [avatarUrl, setAvatarUrl] = useState('')
  const [avatarUploading, setAvatarUploading] = useState(false)
  // Note: email is intentionally NOT editable here. It's owned by Firebase
  // Auth (single source of truth) - changing the Firestore doc without the
  // ID token would desync them and auto-create a duplicate account on login.

  // Live email-verification state (Firebase is the source of truth; the
  // backend snapshot refreshes on next login).
  const [liveVerified, setLiveVerified] = useState<boolean | null>(null)
  const [verifyBusy, setVerifyBusy] = useState(false)
  const [verifyMessage, setVerifyMessage] = useState<{ kind: 'success' | 'error'; text: string } | null>(null)

  const { data: profile, isLoading, isError, error: profileError, refetch, isFetching } = useProfile()

  // The server reason behind a failed refresh, for the banner: the
  // same describeFailure the dashboard error card uses, so a 500 with
  // a detail reads as one instead of a bare "couldn't refresh".
  const profileFailure = isError ? describeFailure('Profile', profileError) : undefined

  // Fallback profile assembled from the auth store (kept in sync on login
  // and after profile saves), so the tab is never blank even if the API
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
        // Never claim verified from the login snapshot: the store holds
        // no verification state at all. The live Firebase check below
        // takes precedence whenever it knows; unknown reads as not
        // verified, so the verification prompt shows instead of a
        // wrong green tick.
        is_verified: firebaseAuth?.currentUser?.emailVerified ?? false,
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
    // Preview locally, then upload straight away: picking a picture
    // is the whole action, there is no second save step for the avatar.
    const reader = new FileReader()
    reader.onloadend = () => {
      if (typeof reader.result === 'string') {
        setAvatarUrl(reader.result)
      }
    }
    reader.readAsDataURL(file)
    setAvatarUploading(true)
    try {
      const url = await uploadAvatar(file)
      setAvatarUrl(url)
      if (display?.id) {
        const res = await api.patch(`/users/${display.id}`, { avatar_url: url })
        const u = res.data
        setUser({ id: u.id, email: u.email, username: u.username, fullName: u.full_name, avatarUrl: u.avatar_url })
        qc.invalidateQueries({ queryKey: keys.profile })
      }
      toast.success('Profile picture updated', 'Your new avatar is live.')
    } catch (err: unknown) {
      toast.error('Upload failed', apiErrorMessage(err, 'Could not upload your profile picture.'))
    } finally {
      setAvatarUploading(false)
    }
  }

  // Update profile. The avatar uploads the moment it is picked
  // (handleImageUpload), so saving here only ever sends the name and
  // the already-live avatar URL, never a file.
  const updateMutation = useMutation({
    mutationFn: async (data: { full_name?: string; email?: string; avatar_url?: string }) => {
      return api.patch(`/users/${display?.id}`, data)
    },
    onSuccess: (res) => {
      const u = res.data
      setUser({ id: u.id, email: u.email, username: u.username, fullName: u.full_name, avatarUrl: u.avatar_url })
      toast.success('Profile updated', 'Your profile has been saved.')
      qc.invalidateQueries({ queryKey: keys.profile })
    },
    onError: (err: unknown) => {
      toast.error('Update failed', apiErrorMessage(err, 'Could not update profile'))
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
      qc.invalidateQueries({ queryKey: keys.profile })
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
    <div className="space-y-8">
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
        fetchErrorDetail={profileFailure}
        retrying={isFetching}
        onRetry={() => { void refetch() }}
        savePending={updateMutation.isPending}
        onSubmit={handleProfileSubmit}
      />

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
