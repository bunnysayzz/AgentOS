import { useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useAuthStore } from '@/stores/authStore'
import PageHeader from '@/components/PageHeader'
import TabBar, { type TabItem } from '@/components/TabBar'
import { UserIcon, ShieldIcon, KeyIcon, InfoIcon, MailIcon, ScrollTextIcon } from '@/components/Icons'
import ProfileTab from '@/components/settings/ProfileTab'
import SecurityTab from '@/components/settings/SecurityTab'
import ApiKeysTab from '@/components/settings/ApiKeysTab'
import AboutTab from '@/components/settings/AboutTab'
import LogsTab from '@/components/settings/LogsTab'
import SandboxTab from '@/components/settings/SandboxTab'
import EmailTab from '@/components/settings/EmailTab'

export type SettingsTab = 'profile' | 'security' | 'api-keys' | 'email' | 'sandbox' | 'logs' | 'about'

/** One Settings surface for the whole app. Sections are data, not
 * hand-rolled markup: to add a section, add one entry to SECTIONS
 * below with a key, a label, an icon, a component, and a visibility
 * rule (visible() gets the signed-in user; leave it out and the tab
 * shows for everyone). The tab lives in the URL (?tab=security), so
 * every tab is deep-linkable and the back button works. */
interface SettingsSection {
  key: SettingsTab
  label: string
  icon: TabItem<SettingsTab>['icon']
  component: React.ComponentType
  visible?: (user: { isSuperuser?: boolean } | null) => boolean
}

const SECTIONS: SettingsSection[] = [
  { key: 'profile', label: 'Profile', icon: UserIcon, component: ProfileTab },
  { key: 'security', label: 'Security', icon: ShieldIcon, component: SecurityTab },
  { key: 'api-keys', label: 'API Keys', icon: KeyIcon, component: ApiKeysTab },
  { key: 'email', label: 'Email', icon: MailIcon, component: EmailTab, visible: (user) => !!user?.isSuperuser },
  { key: 'sandbox', label: 'Sandbox', icon: ScrollTextIcon, component: SandboxTab, visible: (user) => !!user?.isSuperuser },
  { key: 'logs', label: 'Logs', icon: ScrollTextIcon, component: LogsTab, visible: (user) => !!user?.isSuperuser },
  { key: 'about', label: 'About', icon: InfoIcon, component: AboutTab },
  // Admin is not a tab here any more: deployment config lives on its
  // own /admin page, linked from the sidebar for superusers only.
]

export default function Settings() {
  const user = useAuthStore((s) => s.user)
  const [searchParams, setSearchParams] = useSearchParams()
  const visible = SECTIONS.filter((s) => !s.visible || s.visible(user))
  const requested = searchParams.get('tab')
  const active: SettingsTab = visible.some((s) => s.key === requested)
    ? (requested as SettingsTab)
    : 'profile'
  const ActiveComponent = visible.find((s) => s.key === active)!.component
  // Stable identity (#436): a fresh tabs array every render re-ran
  // TabBar's scroll effect and made the pill chase the strip.
  const settingsTabs = useMemo(
    () => visible.map((s) => ({ id: s.key, label: s.label, icon: s.icon })),
    [visible.map((s) => s.key).join('|')],
  )

  return (
    <div className="max-w-3xl mx-auto space-y-6 min-w-0">
      <PageHeader title="Settings" subtitle="Your profile, security, API keys and version" />

      <TabBar
        tabs={settingsTabs}
        active={active}
        onChange={(tab) => setSearchParams({ tab }, { replace: true })}
        ariaLabel="Settings sections"
      />

      <ActiveComponent />
    </div>
  )
}
