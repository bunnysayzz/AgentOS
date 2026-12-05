export interface UserProfile {
  id: string
  email: string
  username: string
  full_name: string | null
  avatar_url: string | null
  is_active: boolean
  is_superuser: boolean
  is_verified: boolean
  totp_enabled?: boolean
  last_login_at: string | null
  created_at: string
  updated_at: string | null
}
