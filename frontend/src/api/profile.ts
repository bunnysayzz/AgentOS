/**
 * Domain API module for the signed-in user's profile (T23 F4): the
 * one profile source. The viewer profile is fetched in exactly one
 * place, under the one key, through this hook.
 *
 * The auth store also holds a user snapshot, but that is the login
 * identity (set at sign-in from Firebase claims), not a profile
 * source: readers that need live profile fields use this hook, and
 * ProfileTab keeps the store user only as a fallback while this query
 * loads or errors, exactly as before.
 */
import { useQuery } from '@tanstack/react-query'
import { keys } from '@/api/keys'
import { fetchViewer, type ViewerProfile } from '@/services/graphql'

export function useProfile() {
  return useQuery<ViewerProfile>({
    queryKey: keys.profile,
    queryFn: () => fetchViewer(),
    retry: 1,
  })
}
