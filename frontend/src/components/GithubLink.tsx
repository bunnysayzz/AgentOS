import { GithubIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'

export const AGENTOS_GITHUB_URL = 'https://github.com/bunnysayzz/AgentOS'

/** GitHub link shipped in the repo code itself, so every self-host
 * shows it: sidebar header and Settings About, guest and signed in. */
export default function GithubLink({
  label = false,
  className,
}: {
  label?: boolean
  className?: string
}) {
  return (
    <a
      href={AGENTOS_GITHUB_URL}
      target="_blank"
      rel="noreferrer"
      aria-label="AgentOS on GitHub"
      title="AgentOS on GitHub"
      data-testid="github-link"
      className={cn(
        'inline-flex h-9 items-center justify-center gap-2 rounded-xl border border-surface-700/30 bg-surface-900/40 px-2 text-surface-400 transition-colors hover:bg-surface-800/60 hover:text-surface-100',
        label ? 'px-3 text-sm font-medium' : 'w-9 shrink-0',
        className,
      )}
    >
      <GithubIcon size={18} />
      {label && <span>GitHub</span>}
    </a>
  )
}
