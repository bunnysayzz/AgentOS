import { Link } from 'react-router-dom'
import MyInvites from '@/components/MyInvites'
import PageHeader from '@/components/PageHeader'
import { useIsGuest } from '@/utils/guest'

export default function Invites() {
  const isGuest = useIsGuest()
  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <PageHeader
        title="Invites for you"
        subtitle={isGuest
          ? 'Invites are addressed to a signed-in email. Sign in with the invited address to see and accept them.'
          : 'Workspaces other people invited you to join. Invites are addressed to your signed-in email and expire after 7 days.'}
      />
      <div className="glass-panel p-5">
        {isGuest ? (
          <div className="space-y-3">
            <p className="text-sm text-surface-400">
              You are browsing as a guest, so there is no invite list to show yet.
              A link sent to a different address cannot be accepted here.
            </p>
            <Link to="/login?next=/invites&reason=Invites+need+an+account" className="btn-primary inline-flex">
              Sign in to see invites
            </Link>
          </div>
        ) : (
          <MyInvites emptyText="No pending invites. When someone invites you, it shows up here." />
        )}
      </div>
    </div>
  )
}
