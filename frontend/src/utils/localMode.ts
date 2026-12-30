// Local mode (single-user, no Firebase): enabled when VITE_LOCAL_MODE=1.
//
// In local mode the backend serves a synthetic local user and no token, so
// the frontend must never require a Firebase token or redirect to login.
// Every local-mode branch in the app reads this one helper, so shared mode
// (VITE_LOCAL_MODE unset) keeps its exact current behaviour.
export function isLocalMode(): boolean {
  return import.meta.env.VITE_LOCAL_MODE === '1'
}

// The synthetic local user the backend returns in local mode. It matches
// the AuthUser shape in stores/authStore.ts (id, email, username, fullName,
// isSuperuser) so pages can treat it like any signed-in user. There is no
// token for it: accessToken stays null and no Bearer header is ever sent.
export const LOCAL_USER = {
  id: 'local-user',
  email: 'local@agentos.local',
  username: 'local',
  fullName: 'Local User',
  isSuperuser: true,
  isVerified: true,
}
