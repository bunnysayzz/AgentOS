import api from '@/services/api'

/** Object storage settings (local disk or any S3-compatible bucket).
 * The secret key is never returned by the API, only whether one is set. */
export interface StorageSettings {
  provider: string
  endpoint_url: string
  bucket: string
  region: string
  access_key_id: string
  addressing_style: string
  key_prefix: string
  secret_configured: boolean
  secret_source: 'env' | 'file' | 'saved' | 'none'
  sources: Record<string, string>
  locked: Record<string, boolean>
}

export async function fetchStorageSettings(): Promise<StorageSettings> {
  const { data } = await api.get('/admin/settings/storage')
  return data
}

export async function saveStorageSettings(
  updates: Record<string, string>,
): Promise<StorageSettings> {
  const { data } = await api.patch('/admin/settings/storage', updates)
  return data.settings
}

export async function testStorageConnection(): Promise<{
  ok: boolean
  backend: string
  detail: string
}> {
  const { data } = await api.post('/admin/settings/storage/test')
  return data
}

/** Download an artifact's stored bytes through the API (S3-backed
 * artifacts redirect to a short-lived presigned URL; local files stream).
 * The axios client carries the auth token, so this works for members. */
export async function downloadStoredArtifact(workspaceId: string, artifactId: string, filename: string) {
  const resp = await api.get(`/workspaces/${workspaceId}/artifacts/${artifactId}/download`, {
    responseType: 'blob',
    maxRedirects: 0,
    validateStatus: (s) => (s >= 200 && s < 300) || s === 302,
  })
  if (resp.status === 302 && resp.headers.location) {
    window.open(resp.headers.location, '_blank', 'noopener')
    return
  }
  const url = URL.createObjectURL(resp.data)
  const el = document.createElement('a')
  el.href = url
  el.download = filename
  el.click()
  URL.revokeObjectURL(url)
}
