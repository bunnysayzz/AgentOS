/**
 * Loading uses the actual AgentOS logo image itself (/logo.png),
 * nothing redrawn. A liquid wave clip rises over it, so the real
 * logo is revealed gradually from the bottom like liquid filling,
 * over a faint ghost of the same logo. The logo never moves:
 * no spin, no zoom, no pulse. Pure CSS, reduced-motion safe.
 */
import { useId } from 'react'

interface LogoLoaderProps {
  size?: number
  label?: string
  className?: string
}

export function LogoLoader({ size = 96, label = 'Loading', className }: LogoLoaderProps) {
  const clipId = useId().replace(/[^a-zA-Z0-9]/g, '')
  return (
    <div
      role="status"
      aria-label={label}
      className={`logo-loader ${className ?? ''}`}
      style={{ width: size, height: size }}
    >
      <svg viewBox="0 0 100 100" className="logo-loader__svg" aria-hidden="true">
        <defs>
          <clipPath id={clipId}>
            <g className="logo-loader__liquid">
              <path d="M-40 0 Q-30 -5 -20 0 T0 0 T20 0 T40 0 T60 0 T80 0 T100 0 T120 0 T140 0 L140 120 L-40 120 Z" />
            </g>
          </clipPath>
        </defs>
        <image href="/logo.png" x="0" y="0" width="100" height="100" preserveAspectRatio="xMidYMid meet" className="logo-loader__ghost" />
        <g clipPath={`url(#${clipId})`}>
          <image href="/logo.png" x="0" y="0" width="100" height="100" preserveAspectRatio="xMidYMid meet" />
          <rect className="logo-loader__tint" x="0" y="0" width="100" height="100" />
        </g>
      </svg>
      <span className="logo-loader__bar" aria-hidden="true"><span /></span>
    </div>
  )
}
