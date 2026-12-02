import { Link } from 'react-router-dom'
import { GUEST_BANNER_TEXT } from '@/utils/guest'

/** Persistent banner on every guest-readable page: one guest role, one
 * banner, one CTA. Guests are read-only; the demo workspace resets hourly.
 * Rendered by Layout, only when the visitor is a guest. */
export default function GuestBanner() {
  return (
    <div
      role="status"
      className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-sm"
    >
      <span className="text-amber-200">{GUEST_BANNER_TEXT}</span>
      <span className="ml-auto flex items-center gap-2">
        <Link to="/register" className="font-semibold text-amber-300 hover:text-amber-200 underline underline-offset-2">
          Sign up
        </Link>
        <span className="text-amber-500/60">/</span>
        <Link to="/login" className="font-semibold text-amber-300 hover:text-amber-200 underline underline-offset-2">
          Log in
        </Link>
      </span>
    </div>
  )
}
