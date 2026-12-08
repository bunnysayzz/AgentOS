import { CameraIcon, MailIcon, RefreshCwIcon, SaveIcon } from '@/components/Icons'
import type { UserProfile } from '@/components/profile/types'
import type { FailureDetail } from '@/utils/apiError'

interface ProfileFormProps {
  /** Undefined while the profile is still loading / failed with no fallback. */
  display?: UserProfile
  fullName: string
  onFullNameChange: (value: string) => void
  email: string
  avatarUrl: string
  avatarUploading: boolean
  onImageUpload: (e: React.ChangeEvent<HTMLInputElement>) => void
  isVerified: boolean | undefined
  verifyBusy: boolean
  verifyMessage: { kind: 'success' | 'error'; text: string } | null
  onResendVerification: () => void
  onRefreshVerification: () => void
  fetchError: boolean
  /** Server reason behind a failed refresh, when known: status and message. */
  fetchErrorDetail?: FailureDetail
  retrying: boolean
  onRetry: () => void
  savePending: boolean
  onSubmit: (e: React.FormEvent) => void
}

/** Profile section: avatar, name, email (Firebase-owned, read-only), verification. */
export default function ProfileForm({
  display, fullName, onFullNameChange, email, avatarUrl, avatarUploading,
  onImageUpload, isVerified, verifyBusy, verifyMessage,
  onResendVerification, onRefreshVerification,
  fetchError, fetchErrorDetail, retrying, onRetry, savePending, onSubmit,
}: ProfileFormProps) {
  return (
    <>
      {/* Profile fetch error - still usable via the optimistic fallback */}
      {fetchError && (
        <div className="flex flex-wrap items-center gap-3 px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/25 text-amber-300 text-sm">
          <span className="flex-1 min-w-0">
            Couldn't refresh your profile from the server. Showing your saved info. Changes you make here will still be applied.
            {fetchErrorDetail && (fetchErrorDetail.status != null || fetchErrorDetail.message) && (
              <span className="block text-amber-200/80 mt-1">
                {fetchErrorDetail.status != null ? `Status ${fetchErrorDetail.status}` : 'Request failed'}
                {fetchErrorDetail.message ? `: ${fetchErrorDetail.message}` : ''}
              </span>
            )}
          </span>
          <button
            type="button"
            onClick={onRetry}
            disabled={retrying}
            className="px-3 py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-200 text-xs font-semibold transition-colors disabled:opacity-50 flex items-center gap-1.5"
          >
            <RefreshCwIcon size={12} />
            {retrying ? 'Retrying…' : 'Retry'}
          </button>
        </div>
      )}

      <form onSubmit={onSubmit} className="glass-panel p-6 space-y-6">
        <div className="flex items-center gap-4 pb-4 border-b border-surface-700/30">
          {/* Avatar Picture Picker */}
          <div className="relative group cursor-pointer w-16 h-16 rounded-full overflow-hidden border-2 border-primary-500/40 hover:border-primary-500 transition-all shadow-md flex-shrink-0">
            {avatarUrl ? (
              <img src={avatarUrl} alt="Avatar" className="w-full h-full object-cover" />
            ) : (
              <div className="w-full h-full bg-surface-800 flex items-center justify-center text-surface-300 font-bold text-lg">
                {fullName ? fullName.charAt(0).toUpperCase() : display?.username?.charAt(0).toUpperCase() || 'U'}
              </div>
            )}
            <label className="absolute inset-0 bg-surface-950/75 opacity-0 group-hover:opacity-100 flex flex-col items-center justify-center text-white text-[10px] font-medium transition-all cursor-pointer">
              <CameraIcon size={16} className="mb-0.5" />
              <span>Change</span>
              <input
                type="file"
                accept="image/*"
                className="hidden"
                onChange={onImageUpload}
              />
            </label>
          </div>

          <div>
            <h2 className="text-lg font-semibold text-surface-100">{fullName || display?.username || 'User'}</h2>
            <p className="text-xs text-surface-400">Username: @{display?.username || 'user'}</p>
            <label className="inline-flex items-center gap-1 mt-1 text-xs text-primary-400 hover:text-primary-300 font-medium cursor-pointer">
              <CameraIcon size={12} />
              <span>{avatarUploading ? 'Uploading…' : 'Upload new picture'}</span>
              <input
                type="file"
                accept="image/*"
                className="hidden"
                onChange={onImageUpload}
              />
            </label>
          </div>
        </div>

        {/* Full Name */}
        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Full Name</label>
          <input
            type="text"
            value={fullName}
            onChange={(e) => onFullNameChange(e.target.value)}
            placeholder="Your full name"
            className="input-field"
          />
        </div>

        {/* Email - managed by Firebase Auth; not editable here to keep the
            Firestore doc in sync with the ID token (prevents duplicate accounts) */}
        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Email</label>
          <input
            type="email"
            value={email}
            readOnly
            disabled
            placeholder="email@example.com"
            className="input-field opacity-70 cursor-not-allowed"
          />
          <p className="text-xs text-surface-500 mt-1">
            Your email is managed by your Firebase account. To change it, update it in Google/Firebase and sign in again.
          </p>
        </div>

        {/* Verification status - live from Firebase when available */}
        <div className="flex items-center gap-2 text-xs">
          <span className={isVerified ? 'text-emerald-400' : 'text-amber-400'}>
            {isVerified ? '✅ Verified' : '⚠️ Not verified'}
          </span>
          {display?.created_at && (
            <>
              <span className="text-surface-600">|</span>
              <span className="text-surface-500">
                Joined {new Date(display.created_at).toLocaleDateString()}
              </span>
            </>
          )}
          {display?.last_login_at && (
            <>
              <span className="text-surface-600">|</span>
              <span className="text-surface-500">
                Last login: {new Date(display.last_login_at).toLocaleDateString()}
              </span>
            </>
          )}
        </div>

        {!isVerified && (
          <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 p-4 space-y-3">
            <div className="flex items-start gap-2.5">
              <MailIcon size={16} className="text-amber-400 mt-0.5 flex-shrink-0" />
              <div className="text-sm text-amber-200">
                <p className="font-medium text-amber-100">Your email isn't verified yet</p>
                <p className="text-amber-200/80 mt-0.5">
                  Verify it to secure your account and confirm it belongs to you.
                </p>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={onResendVerification}
                disabled={verifyBusy}
                className="px-3 py-1.5 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-amber-200 text-xs font-semibold transition-colors disabled:opacity-50 flex items-center gap-1.5"
              >
                <MailIcon size={12} />
                {verifyBusy ? 'Sending…' : 'Resend verification email'}
              </button>
              <button
                type="button"
                onClick={onRefreshVerification}
                disabled={verifyBusy}
                className="px-3 py-1.5 rounded-lg bg-surface-900/60 hover:bg-surface-800/70 border border-surface-700/40 text-surface-300 text-xs font-semibold transition-colors disabled:opacity-50 flex items-center gap-1.5"
              >
                <RefreshCwIcon size={12} className={verifyBusy ? 'animate-spin' : ''} />
                Refresh status
              </button>
            </div>
            {verifyMessage && (
              <p className={`text-xs ${verifyMessage.kind === 'success' ? 'text-emerald-300' : 'text-red-400'}`}>
                {verifyMessage.text}
              </p>
            )}
          </div>
        )}

        <div className="pt-2">
          <button
            type="submit"
            disabled={savePending || avatarUploading}
            className="btn-primary flex items-center gap-2"
          >
            <SaveIcon size={16} />
            {savePending || avatarUploading ? 'Saving...' : 'Save Changes'}
          </button>
        </div>
      </form>
    </>
  )
}
