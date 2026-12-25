/**
 * Real brand marks for connector cards (#415). Inline SVG so cards
 * render instantly with no network fetch and no generic letter
 * tiles. Each mark uses the brand's own shapes/colors; unknown ids
 * fall back to a plain plug glyph, never a letter.
 */

const GOOGLE = (
  <>
    <path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.6-.4-3.9z" transform="scale(0.5)" />
    <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 8 3l5.7-5.7C34.3 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" transform="scale(0.5)" />
    <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" transform="scale(0.5)" />
    <path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C36.9 39.2 44 34 44 24c0-1.3-.1-2.6-.4-3.9z" transform="scale(0.5)" />
  </>
)

const GITHUB = (
  <path
    fill="currentColor"
    d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.58.11.79-.25.79-.55v-2.15c-3.2.7-3.87-1.36-3.87-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.19 1.76 1.19 1.03 1.76 2.69 1.25 3.35.96.1-.75.4-1.25.72-1.54-2.55-.29-5.23-1.28-5.23-5.68 0-1.26.45-2.28 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.17 1.18a11 11 0 0 1 5.78 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.76.11 3.05.74.81 1.19 1.83 1.19 3.09 0 4.41-2.69 5.38-5.25 1.28.41.36.78 1.06 0 2.14v3.17c0 .31.21.67.8.55A11.51 11.51 0 0 0 23.5 12C23.5 5.65 18.35.5 12 .5z"
  />
)

const SLACK = (
  <>
    <path fill="#E01E5A" d="M9.9 14.1a2.1 2.1 0 1 1-2.1-2.1h2.1v2.1zm1.05 0a2.1 2.1 0 1 1 4.2 0v5.25a2.1 2.1 0 1 1-4.2 0V14.1z" transform="translate(-1.5 -1.5) scale(1.1)" />
    <path fill="#36C5F0" d="M9.9 9.9a2.1 2.1 0 1 1 2.1-2.1v2.1H9.9zm0 1.05a2.1 2.1 0 1 1 0 4.2H4.65a2.1 2.1 0 1 1 0-4.2H9.9z" transform="translate(-1.5 -1.5) scale(1.1)" />
    <path fill="#2EB67D" d="M14.1 9.9a2.1 2.1 0 1 1 2.1 2.1h-2.1V9.9zm-1.05 0a2.1 2.1 0 1 1-4.2 0V4.65a2.1 2.1 0 1 1 4.2 0V9.9z" transform="translate(-1.5 -1.5) scale(1.1)" />
    <path fill="#ECB22E" d="M14.1 14.1a2.1 2.1 0 1 1-2.1 2.1v-2.1h2.1zm0-1.05a2.1 2.1 0 1 1 0-4.2h5.25a2.1 2.1 0 1 1 0 4.2H14.1z" transform="translate(-1.5 -1.5) scale(1.1)" />
  </>
)

const TELEGRAM = (
  <>
    <circle cx="12" cy="12" r="10" fill="#26A5E4" />
    <path fill="#fff" d="M17.9 7.1 15.6 17.6c-.17.76-.63.95-1.28.59l-3.54-2.61-1.71 1.65c-.19.19-.35.35-.71.35l.26-3.67 6.68-6.03c.29-.26-.06-.4-.45-.14L6.6 12.9 3.05 11.79c-.77-.24-.79-.77.16-1.14l13.87-5.35c.64-.24 1.2.15 1 .9z" transform="scale(0.92) translate(1 1)" />
  </>
)

const DISCORD = (
  <path
    fill="#5865F2"
    d="M18.6 5.3A16.4 16.4 0 0 0 14.6 4l-.2.4a13.3 13.3 0 0 1 3.5 1.8 12.6 12.6 0 0 0-11.8 0A13.3 13.3 0 0 1 9.6 4.4L9.4 4a16.3 16.3 0 0 0-4 1.3C2.9 9.1 2.2 12.8 2.5 16.5a16.6 16.6 0 0 0 5 2.5l.4-.7a10.7 10.7 0 0 1-1.7-.8l.4-.3a11.8 11.8 0 0 0 10.8 0l.4.3c-.5.3-1.1.6-1.7.8l.4.7a16.5 16.5 0 0 0 5-2.5c.4-4.3-.6-8-2.9-11.2zM8.7 14.6c-1 0-1.8-.9-1.8-2s.8-2 1.8-2 1.8.9 1.8 2-.8 2-1.8 2zm6.6 0c-1 0-1.8-.9-1.8-2s.8-2 1.8-2 1.8.9 1.8 2-.8 2-1.8 2z"
  />
)

const NOTION = (
  <>
    <rect x="3" y="3" width="18" height="18" rx="3" fill="currentColor" />
    <path fill="var(--notion-cut, #fff)" d="M8.2 17.5v-11h2.5l4.9 7.6V6.5h2.2v11h-2.5L10.4 9.9v7.6H8.2z" />
  </>
)

const POSTGRES = (
  <path
    fill="#336791"
    d="M12 2.5c4.6 0 8.2 2.9 8.2 6.7 0 2.4-1.3 4.3-2.9 5.6.3 1.2.2 2.6-.5 3.7-.6 1-1.7 1.6-2.9 1.7l-1.6.2c-.3 0-.5.3-.5.6v.9c0 .3-.2.6-.6.6H8.9c-.4 0-.6-.3-.6-.6v-3.1c0-.4.3-.7.7-.7h2.6c1.5 0 2.7-1.1 2.8-2.6-1 .5-2.2.8-3.5.8-4 0-7.1-2.6-7.1-6.1C3.8 5.4 7.4 2.5 12 2.5zm-4.6 5.1a1.3 1.3 0 1 0 0 2.6 1.3 1.3 0 0 0 0-2.6z"
  />
)

const HTTP = (
  <g fill="none" stroke="#38BDF8" strokeWidth="1.7">
    <circle cx="12" cy="12" r="9" />
    <path d="M3 12h18M12 3c2.5 2.6 3.8 5.7 3.8 9S14.5 18.4 12 21c-2.5-2.6-3.8-5.7-3.8-9S9.5 5.6 12 3z" />
  </g>
)

const WHATSAPP = (
  <>
    <circle cx="12" cy="12" r="10" fill="#25D366" />
    <path fill="#fff" d="M12 5.2a6.7 6.7 0 0 0-5.7 10.2L5.4 19l3.7-1A6.7 6.7 0 1 0 12 5.2zm3.4 9.3c-.1.4-.8.8-1.1.8-.3.1-.7.1-2.2-.5-1.9-.7-3-2.6-3.1-2.8-.1-.1-.7-1-.7-1.9s.4-1.3.6-1.5c.2-.2.4-.2.5-.2h.4c.1 0 .3 0 .4.3l.6 1.4c.1.1.1.3 0 .4l-.3.4-.3.4c-.1.1-.2.3-.1.5.5.9 1.1 1.5 2 1.9.2.1.4.1.5-.1l.7-.8c.1-.2.3-.2.5-.1l1.4.7c.2.1.4.2.4.3 0 .1 0 .4-.2.6z" />
  </>
)

const MARKS: Record<string, React.ReactNode> = {
  google: GOOGLE,
  github: GITHUB,
  slack: SLACK,
  telegram: TELEGRAM,
  discord: DISCORD,
  notion: NOTION,
  postgres: POSTGRES,
  http: HTTP,
  whatsapp: WHATSAPP,
}

export default function ConnectorLogo({
  id,
  name,
  size = 36,
}: {
  id: string
  name: string
  size?: number
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      role="img"
      aria-label={`${name} logo`}
      data-testid={`connector-logo-${id}`}
      className="flex-shrink-0"
    >
      {MARKS[id] ?? HTTP}
    </svg>
  )
}
