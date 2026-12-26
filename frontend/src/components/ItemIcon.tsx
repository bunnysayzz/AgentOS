import {
  ArchiveIcon, BarChart3Icon, BotIcon, BrainIcon, CalendarIcon, ClockIcon,
  CodeIcon, CompassIcon, CpuIcon, DatabaseIcon, FileTextIcon, GlobeIcon,
  HashIcon, LayersIcon, LinkIcon, MailIcon, MessageSquareIcon, PlayIcon,
  RouteIcon, SearchIcon, ShieldCheckIcon, SparklesIcon, StarIcon,
  TrendingUpIcon, UsersIcon, WebhookIcon, WorkflowIcon, WrenchIcon, ZapIcon,
} from '@/components/Icons'
import type { IconProps } from '@/components/Icons'

/** Distinct icon per item, varied by kind and category.
 *
 * List cards used to render one glyph for every row (every agent a bot,
 * every prompt a speech bubble), so a list read as identical tiles.
 * The icon now follows what the item is: its type or trigger first,
 * then category keywords in its name and description, then a stable
 * hash of the name so two plain items still differ. The chosen icon
 * name is exposed as data-icon so tests can pin the variation without
 * depending on SVG paths. */

export type ItemKind = 'agent' | 'workflow' | 'prompt' | 'tool'

type IconCmp = React.FC<IconProps>

const KEYWORD_ICONS: [RegExp, string, IconCmp][] = [
  [/support|helpdesk|chat|conversation|assistant/, 'message', MessageSquareIcon],
  [/research|search|browse|investigat|scout/, 'compass', CompassIcon],
  [/code|dev|engineer|program|debug|review/, 'code', CodeIcon],
  [/write|content|blog|copy|brief|document|doc\b/, 'file', FileTextIcon],
  [/data|analy|report|metric|insight|chart/, 'chart', BarChart3Icon],
  [/sales|market|growth|lead|campaign/, 'trending', TrendingUpIcon],
  [/email|mail|inbox|newsletter/, 'mail', MailIcon],
  [/memory|knowledge|learn|recall/, 'brain', BrainIcon],
  [/team|people|hr\b|hiring|onboard/, 'users', UsersIcon],
  [/secur|approval|approve|compliance|audit/, 'shield', ShieldCheckIcon],
  [/database|sql|postgres|mysql|mongo|storage/, 'database', DatabaseIcon],
  [/web|http|api|fetch|url|site/, 'globe', GlobeIcon],
  [/schedule|cron|daily|weekly|reminder/, 'clock', ClockIcon],
  [/summar|digest|extract/, 'layers', LayersIcon],
  [/plan|roadmap|strategy|route/, 'route', RouteIcon],
]

const FALLBACKS: Record<ItemKind, [string, IconCmp][]> = {
  agent: [
    ['bot', BotIcon], ['sparkles', SparklesIcon], ['cpu', CpuIcon],
    ['star', StarIcon], ['compass', CompassIcon], ['brain', BrainIcon],
  ],
  workflow: [
    ['workflow', WorkflowIcon], ['route', RouteIcon], ['zap', ZapIcon],
    ['layers', LayersIcon], ['play', PlayIcon], ['hash', HashIcon],
  ],
  prompt: [
    ['message', MessageSquareIcon], ['file', FileTextIcon],
    ['sparkles', SparklesIcon], ['hash', HashIcon], ['star', StarIcon],
    ['layers', LayersIcon],
  ],
  tool: [
    ['wrench', WrenchIcon], ['zap', ZapIcon], ['link', LinkIcon],
    ['archive', ArchiveIcon], ['cpu', CpuIcon], ['search', SearchIcon],
  ],
}

const TYPE_ICONS: Record<string, [string, IconCmp]> = {
  // Tool types
  webhook: ['webhook', WebhookIcon],
  http: ['globe', GlobeIcon],
  mcp: ['cpu', CpuIcon],
  builtin: ['code', CodeIcon],
  function: ['zap', ZapIcon],
  database: ['database', DatabaseIcon],
  search: ['search', SearchIcon],
  email: ['mail', MailIcon],
  // Workflow triggers
  manual: ['play', PlayIcon],
  schedule: ['calendar', CalendarIcon],
  scheduled: ['calendar', CalendarIcon],
  cron: ['clock', ClockIcon],
  event: ['zap', ZapIcon],
  api: ['globe', GlobeIcon],
}

function hashName(name: string): number {
  let h = 0
  for (let i = 0; i < name.length; i += 1) {
    h = (h * 31 + name.charCodeAt(i)) >>> 0
  }
  return h
}

export function pickItemIcon(
  kind: ItemKind,
  name: string,
  category?: string | null,
  description?: string | null,
): [string, IconCmp] {
  const type = (category || '').trim().toLowerCase()
  // A specific type or trigger wins. "manual" is the default trigger
  // on most workflows and "builtin" is the generic tool type, so
  // both only decide when nothing else does (#458): a builtin
  // weather or search tool should get its keyword glyph, not the
  // same code glyph as every other builtin.
  const generic = type === 'manual' || type === 'builtin'
  if (type && !generic && TYPE_ICONS[type]) return TYPE_ICONS[type]
  const haystack = `${name} ${generic ? '' : type} ${description || ''}`.toLowerCase()
  for (const [pattern, iconName, Icon] of KEYWORD_ICONS) {
    if (pattern.test(haystack)) return [iconName, Icon]
  }
  if (generic) return TYPE_ICONS[type]
  const fallbacks = FALLBACKS[kind]
  return fallbacks[hashName(name || kind) % fallbacks.length]
}

export default function ItemIcon({
  kind,
  name,
  category,
  description,
  size = 18,
  className,
}: {
  kind: ItemKind
  name: string
  category?: string | null
  description?: string | null
  size?: number
  className?: string
}) {
  const [iconName, Icon] = pickItemIcon(kind, name, category, description)
  return (
    <span data-icon={iconName} data-item-kind={kind} className="inline-flex">
      <Icon size={size} className={className} />
    </span>
  )
}
