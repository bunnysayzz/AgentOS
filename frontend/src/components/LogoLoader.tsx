/**
 * Full-page loading mark: SVG recreation of the AgentOS logo (robot head
 * over the isometric platform with its five icon tiles). Head floats
 * gently, eyes blink, tiles light in sequence, indeterminate bar below.
 * No spin, no zoom, no fake percent, no timers: this renders only while
 * real loading is in flight (route chunk, session restore) and unmounts
 * the moment that work is done. Small inline loaders stay small spinners
 * elsewhere. Pure CSS animation, reduced-motion safe (see index.css).
 */
import { useId } from 'react'
import type { CSSProperties } from 'react'

interface LogoLoaderProps {
  size?: number
  label?: string
  className?: string
}

export function LogoLoader({ size = 200, label = 'Loading', className }: LogoLoaderProps) {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, '')
  return (
    <div
      role="status"
      aria-label={label}
      className={`logo-loader ${className ?? ''}`}
      style={{ width: size }}
    >
      <svg viewBox="0 0 400 400" className="logo-loader__svg" aria-hidden="true">
              <defs>

                <linearGradient id={`${uid}-headShellGrad`} x1="20%" y1="5%" x2="85%" y2="95%">
                  <stop offset="0%" stopColor="#384152" />
                  <stop offset="35%" stopColor="#171b24" />
                  <stop offset="80%" stopColor="#0b0e14" />
                  <stop offset="100%" stopColor="#1e2430" />
                </linearGradient>


                <linearGradient id={`${uid}-headSpecularGrad`} x1="0%" y1="0%" x2="0%" y2="100%">
                  <stop offset="0%" stopColor="#ffffff" stopOpacity="0.22" />
                  <stop offset="100%" stopColor="#ffffff" stopOpacity="0.0" />
                </linearGradient>


                <linearGradient id={`${uid}-visorBezelGrad`} x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stopColor="#090c10" />
                  <stop offset="50%" stopColor="#28303d" />
                  <stop offset="100%" stopColor="#0d1117" />
                </linearGradient>


                <linearGradient id={`${uid}-earPodGrad`} x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stopColor="#2c3442" />
                  <stop offset="55%" stopColor="#12161f" />
                  <stop offset="100%" stopColor="#080a0f" />
                </linearGradient>


                <linearGradient id={`${uid}-neckCylGrad`} x1="0%" y1="0%" x2="100%" y2="0%">
                  <stop offset="0%" stopColor="#cbd2dc" />
                  <stop offset="28%" stopColor="#f8fafc" />
                  <stop offset="68%" stopColor="#ffffff" />
                  <stop offset="100%" stopColor="#bcc5d1" />
                </linearGradient>


                <linearGradient id={`${uid}-neckShadowGrad`} x1="0%" y1="0%" x2="0%" y2="100%">
                  <stop offset="0%" stopColor="#0f172a" stopOpacity="0.28" />
                  <stop offset="32%" stopColor="#0f172a" stopOpacity="0.0" />
                  <stop offset="82%" stopColor="#94a3b8" stopOpacity="0.06" />
                  <stop offset="100%" stopColor="#94a3b8" stopOpacity="0.24" />
                </linearGradient>


                <linearGradient id={`${uid}-baseTopGrad`} x1="15%" y1="0%" x2="85%" y2="100%">
                  <stop offset="0%" stopColor="#363e4d" />
                  <stop offset="48%" stopColor="#232934" />
                  <stop offset="100%" stopColor="#171c24" />
                </linearGradient>


                <linearGradient id={`${uid}-baseLeftWallGrad`} x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stopColor="#181d26" />
                  <stop offset="100%" stopColor="#0a0d12" />
                </linearGradient>


                <linearGradient id={`${uid}-baseRightWallGrad`} x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stopColor="#0e1218" />
                  <stop offset="100%" stopColor="#05070a" />
                </linearGradient>


                <linearGradient id={`${uid}-wellRecessGrad`} x1="0%" y1="0%" x2="0%" y2="100%">
                  <stop offset="0%" stopColor="#dce2ea" />
                  <stop offset="45%" stopColor="#f8fafc" />
                  <stop offset="100%" stopColor="#ffffff" />
                </linearGradient>


                <linearGradient id={`${uid}-tileDarkGrad`} x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stopColor="#1b202b" />
                  <stop offset="100%" stopColor="#0e1218" />
                </linearGradient>
              </defs>


              <ellipse cx="200" cy="356" rx="135" ry="22" fill="#0f172a" className="logo-loader__shadow" />


              <g id="agent-base-group">

                <path
                  d="M 28 242
                     L 28 263
                     C 28 271, 34 277, 44 283
                     L 180 356
                     C 193 363, 207 363, 220 356
                     L 356 283
                     C 366 277, 372 271, 372 263
                     L 372 242
                     L 200 336 Z"
                  fill={`url(#${uid}-baseLeftWallGrad)`}
                />
                <path
                  d="M 200 336
                     L 372 242
                     L 372 263
                     C 372 271, 366 277, 356 283
                     L 220 356
                     C 212 360, 206 361.5, 200 361.5 Z"
                  fill={`url(#${uid}-baseRightWallGrad)`}
                />


                <path
                  d="M 182 152
                     C 193 146, 207 146, 218 152
                     L 360 228
                     C 374 235.5, 374 248.5, 360 256
                     L 218 332
                     C 207 338, 193 338, 182 332
                     L 40 256
                     C 26 248.5, 26 235.5, 40 228 Z"
                  className="logo-loader__platform-top" fill={`url(#${uid}-baseTopGrad)`}
                  stroke="#475569"
                  strokeWidth="1.2"
                  strokeOpacity="0.45"
                />


                <path
                  d="M 32 246
                     C 34 250, 37 253, 42 256
                     L 182 331
                     C 193 337, 207 337, 218 331
                     L 358 256
                     C 363 253, 366 250, 368 246"
                  fill="none"
                  className="logo-loader__platform-rim" stroke="#94a3b8"
                  strokeWidth="1.3"
                  strokeOpacity="0.45"
                />


                <path
                  d="M 189 175
                     C 196 171, 204 171, 211 175
                     L 285 215
                     C 294 220, 294 228, 285 233
                     L 211 273
                     C 204 277, 196 277, 189 273
                     L 115 233
                     C 106 228, 106 220, 115 215 Z"
                  fill={`url(#${uid}-wellRecessGrad)`}
                  stroke="#11161f"
                  strokeWidth="2.5"
                />


                <g className="logo-loader__tile" style={{ '--tile-delay': '0.0s' } as CSSProperties}>
                  <path
                    className="logo-loader__tile-cap"
                    d="M 85 227 L 117 244 C 121 246, 121 250, 117 252 L 95 264 C 91 266, 85 266, 81 264 L 49 247 C 45 245, 45 241, 49 239 L 71 227 C 75 225, 81 225, 85 227 Z"
                    fill={`url(#${uid}-tileDarkGrad)`}
                    stroke="#64748b"
                    strokeWidth="1.1"
                    strokeOpacity="0.55"
                  />
                  <g transform="translate(83, 245.5) rotate(-28) skewX(34) scale(0.76, 0.56)">
                    <path
                      className="logo-loader__glyph-fill"
                      fill="#ffffff"
                      d="M -14 -12 H -4 C -4 -16, 4 -16, 4 -12 H 14 V -3 C 18 -3, 18 4, 14 4 V 13 H 4 C 4 9, -3 9, -3 13 H -14 V 4 C -10 4, -10 -3, -14 -3 Z"
                    />
                  </g>
                </g>


                <g className="logo-loader__tile" style={{ '--tile-delay': '0.5s' } as CSSProperties}>
                  <path
                    className="logo-loader__tile-cap"
                    d="M 141 257 L 173 274 C 177 276, 177 280, 173 282 L 151 294 C 147 296, 141 296, 137 294 L 105 277 C 101 275, 101 271, 105 269 L 127 257 C 131 255, 137 255, 141 257 Z"
                    fill={`url(#${uid}-tileDarkGrad)`}
                    stroke="#64748b"
                    strokeWidth="1.1"
                    strokeOpacity="0.55"
                  />
                  <g transform="translate(139, 275.5) rotate(-28) skewX(34) scale(0.78, 0.58)">
                    <path
                      className="logo-loader__glyph-stroke"
                      stroke="#ffffff"
                      strokeWidth="2.6"
                      fill="none"
                      strokeLinecap="round"
                      d="M 0 -6 V 1 M -10 1 H 10 M -10 1 V 6 M 10 1 V 6"
                    />
                    <rect className="logo-loader__glyph-fill" x="-5.5" y="-13" width="11" height="7" rx="2" fill="#ffffff" />
                    <rect className="logo-loader__glyph-fill" x="-15.5" y="6" width="11" height="7" rx="2" fill="#ffffff" />
                    <rect className="logo-loader__glyph-fill" x="4.5" y="6" width="11" height="7" rx="2" fill="#ffffff" />
                  </g>
                </g>


                <g className="logo-loader__tile" style={{ '--tile-delay': '1.0s' } as CSSProperties}>
                  <path
                    className="logo-loader__tile-cap"
                    d="M 200 286 L 231 302.5 C 235 304.5, 235 308.5, 231 310.5 L 207 323.5 C 203 325.5, 197 325.5, 193 323.5 L 169 310.5 C 165 308.5, 165 304.5, 169 302.5 L 193 289.5 C 196 288, 198 287, 200 286 Z"
                    fill={`url(#${uid}-tileDarkGrad)`}
                    stroke="#64748b"
                    strokeWidth="1.1"
                    strokeOpacity="0.55"
                  />
                  <g transform="translate(200, 306) scale(1, 0.64)">
                    <path
                      className="logo-loader__glyph-stroke"
                      stroke="#ffffff"
                      strokeWidth="3.2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      fill="none"
                      d="M -9 -7 L -17 0 L -9 7 M 9 -7 L 17 0 L 9 7 M 3 -9 L -3 9"
                    />
                  </g>
                </g>


                <g className="logo-loader__tile" style={{ '--tile-delay': '1.5s' } as CSSProperties}>
                  <path
                    className="logo-loader__tile-cap"
                    d="M 259 257 L 295 269 C 299 271, 299 275, 295 277 L 263 294 C 259 296, 253 296, 249 294 L 227 282 C 223 280, 223 276, 227 274 L 259 257 Z"
                    fill={`url(#${uid}-tileDarkGrad)`}
                    stroke="#64748b"
                    strokeWidth="1.1"
                    strokeOpacity="0.55"
                  />
                  <g transform="translate(261, 275.5) rotate(28) skewX(-34) scale(0.78, 0.58)">
                    <ellipse className="logo-loader__glyph-fill" cx="0" cy="-9" rx="13" ry="4.5" fill="#ffffff" />
                    <path className="logo-loader__glyph-fill" d="M -13 -3.5 C -13 -0.5, 13 -0.5, 13 -3.5 V 1.5 C 13 4.5, -13 4.5, -13 1.5 Z" fill="#ffffff" />
                    <path className="logo-loader__glyph-fill" d="M -13 5.5 C -13 8.5, 13 8.5, 13 5.5 V 10.5 C 13 13.5, -13 13.5, -13 10.5 Z" fill="#ffffff" />
                  </g>
                </g>


                <g className="logo-loader__tile" style={{ '--tile-delay': '2.0s' } as CSSProperties}>
                  <path
                    className="logo-loader__tile-cap"
                    d="M 315 227 L 351 239 C 355 241, 355 245, 351 247 L 319 264 C 315 266, 309 266, 305 264 L 283 252 C 279 250, 279 246, 283 244 L 315 227 Z"
                    fill={`url(#${uid}-tileDarkGrad)`}
                    stroke="#64748b"
                    strokeWidth="1.1"
                    strokeOpacity="0.55"
                  />
                  <g transform="translate(317, 245.5) rotate(28) skewX(-34) scale(0.78, 0.58)">
                    <rect className="logo-loader__glyph-fill" x="-13" y="-10" width="26" height="4.5" rx="2.2" fill="#ffffff" />
                    <rect className="logo-loader__glyph-fill" x="-13" y="-2" width="19" height="4.5" rx="2.2" fill="#ffffff" />
                    <rect className="logo-loader__glyph-fill" x="-13" y="6" width="12" height="4.5" rx="2.2" fill="#ffffff" />
                  </g>
                </g>
              </g>


              <g id="agent-neck-group">
                <path
                  d="M 157 166
                     L 243 166
                     C 243 196, 250 214, 267 224
                     C 242 242, 158 242, 133 224
                     C 150 214, 157 196, 157 166 Z"
                  fill={`url(#${uid}-neckCylGrad)`}
                />
                <path
                  d="M 157 166
                     L 243 166
                     C 243 196, 250 214, 267 224
                     C 242 242, 158 242, 133 224
                     C 150 214, 157 196, 157 166 Z"
                  fill={`url(#${uid}-neckShadowGrad)`}
                />
              </g>


              <g className="logo-loader__head">

                <path
                  d="M 122 76
                     C 104 82, 98 98, 98 114
                     C 98 130, 104 146, 122 152 Z"
                  fill={`url(#${uid}-earPodGrad)`}
                  stroke="#090c10"
                  strokeWidth="2"
                />
                <path
                  d="M 114 86 C 105 93, 103 103, 103 114 C 103 125, 105 135, 114 142"
                  fill="none"
                  stroke="#94a3b8"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeOpacity="0.35"
                />


                <path
                  d="M 278 76
                     C 296 82, 302 98, 302 114
                     C 302 130, 296 146, 278 152 Z"
                  fill={`url(#${uid}-earPodGrad)`}
                  stroke="#090c10"
                  strokeWidth="2"
                />
                <path
                  d="M 286 86 C 295 93, 297 103, 297 114 C 297 125, 295 135, 286 142"
                  fill="none"
                  stroke="#94a3b8"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeOpacity="0.35"
                />


                <rect
                  x="114"
                  y="42"
                  width="172"
                  height="136"
                  rx="64"
                  ry="64"
                  fill={`url(#${uid}-headShellGrad)`}
                  stroke="#090c10"
                  strokeWidth="3"
                />


                <path
                  d="M 142 52
                     C 162 45, 238 45, 258 52
                     C 272 58, 278 72, 276 86
                     C 256 72, 144 72, 124 86
                     C 122 72, 128 58, 142 52 Z"
                  fill={`url(#${uid}-headSpecularGrad)`}
                />


                <rect
                  x="130"
                  y="66"
                  width="140"
                  height="88"
                  rx="42"
                  ry="42"
                  fill={`url(#${uid}-visorBezelGrad)`}
                  stroke="#475569"
                  strokeWidth="1.4"
                  strokeOpacity="0.55"
                />


                <rect
                  x="135"
                  y="71"
                  width="130"
                  height="78"
                  rx="37"
                  ry="37"
                  fill="#ffffff"
                />


                <rect
                  className="logo-loader__eye"
                  x="162"
                  y="93"
                  width="18"
                  height="34"
                  rx="9"
                  ry="9"
                  fill="#0d1117"
                />


                <rect
                  className="logo-loader__eye"
                  x="220"
                  y="93"
                  width="18"
                  height="34"
                  rx="9"
                  ry="9"
                  fill="#0d1117"
                />
              </g>
            </svg>
      <span className="logo-loader__bar" aria-hidden="true"><span /></span>
    </div>
  )
}
