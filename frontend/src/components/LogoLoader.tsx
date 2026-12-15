/**
 * Loading mark traced from the actual AgentOS logo: robot head capsule,
 * face, neck and isometric platform with its five icon tiles.
 * Liquid fill rises and waves inside the outline, never a full solid
 * logo. The mark itself never moves: no spin, no zoom, no pulse.
 * Variants: liquid (default), sweep (light pass over the liquid),
 * icons (platform tiles light in sequence, eyes glow).
 * Pure CSS, no JS loop, reduced-motion safe.
 */
import { useId } from 'react'

export type LogoLoaderVariant = 'liquid' | 'sweep' | 'icons'

interface LogoLoaderProps {
  size?: number
  variant?: LogoLoaderVariant
  label?: string
  className?: string
}

const TILES = [
  'M14 66 L24 61 L34 66 L24 71 Z',
  'M27 74 L37 69 L47 74 L37 79 Z',
  'M40 82 L50 77 L60 82 L50 87 Z',
  'M55 74 L65 69 L75 74 L65 79 Z',
  'M68 66 L78 61 L88 66 L78 71 Z',
]

export function LogoLoader({ size = 96, variant = 'liquid', label = 'Loading', className }: LogoLoaderProps) {
  const clipId = useId().replace(/[^a-zA-Z0-9]/g, '')
  return (
    <div
      role="status"
      aria-label={label}
      data-variant={variant}
      className={`logo-loader logo-loader--${variant} ${className ?? ''}`}
      style={{ width: size, height: size }}
    >
      <svg viewBox="0 0 100 100" className="logo-loader__svg" aria-hidden="true" fill="none">
        <defs>
          <clipPath id={clipId}>
            <rect x="27" y="7" width="46" height="35" rx="17" />
            <path d="M50 46 L93 68 L50 93 L7 68 Z" />
          </clipPath>
        </defs>
        <g clipPath={`url(#${clipId})`}>
          <g className="logo-loader__liquid">
            <path className="logo-loader__wave logo-loader__wave--back" d="M-40 0 Q-30 -4 -20 0 T0 0 T20 0 T40 0 T60 0 T80 0 T100 0 T120 0 T140 0 L140 110 L-40 110 Z" />
            <path className="logo-loader__wave" d="M-40 3 Q-30 -1 -20 3 T0 3 T20 3 T40 3 T60 3 T80 3 T100 3 T120 3 T140 3 L140 110 L-40 110 Z" />
          </g>
        </g>
        <rect className="logo-loader__path" x="27" y="7" width="46" height="35" rx="17" pathLength={100} />
        <rect className="logo-loader__path logo-loader__path--face" x="35" y="15" width="30" height="19" rx="9" pathLength={100} />
        <path className="logo-loader__path logo-loader__path--neck" d="M42 42 L40 54 M58 42 L60 54" pathLength={100} />
        <path className="logo-loader__path logo-loader__path--platform" d="M50 46 L93 68 L50 93 L7 68 Z" pathLength={100} />
        <path className="logo-loader__path logo-loader__path--inner" d="M50 54 L76 68 L50 82 L24 68 Z" pathLength={100} />
        {TILES.map((d, i) => (
          <path key={d} className="logo-loader__tile" style={{ animationDelay: `${i * 0.18}s` }} d={d} />
        ))}
        <circle className="logo-loader__eye" cx="44" cy="24" r="2.4" />
        <circle className="logo-loader__eye" cx="56" cy="24" r="2.4" />
      </svg>
      <span className="logo-loader__sweep" aria-hidden="true" />
      <span className="logo-loader__bar" aria-hidden="true"><span /></span>
    </div>
  )
}
