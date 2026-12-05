import MyInvites from '@/components/MyInvites'
import PageHeader from '@/components/PageHeader'

export default function Invites() {
  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <PageHeader
        title="Invites for you"
        subtitle="Workspaces other people invited you to join. Invites are addressed to your signed-in email and expire after 7 days."
      />
      <div className="glass-panel p-5">
        <MyInvites emptyText="No pending invites. When someone invites you, it shows up here." />
      </div>
    </div>
  )
}
