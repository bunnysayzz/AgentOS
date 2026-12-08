import PageHeader from '@/components/PageHeader'
import AdminTab from '@/components/settings/AdminTab'

/** Admin is its own page, not a Settings tab: deployment config is
 * not user settings, and only superusers see the sidebar entry.
 * AdminTab still guards itself: a non-superuser who lands here by
 * URL gets its "Admin only" panel instead of the settings. */
export default function Admin() {
  return (
    <div className="max-w-3xl mx-auto space-y-6 min-w-0">
      <PageHeader title="Admin" subtitle="Deployment settings for this instance" />
      <AdminTab />
    </div>
  )
}
