import { describe, expect, it, vi } from 'vitest'
import { artifactContent, downloadArtifact } from './Artifacts'

describe('artifactContent / downloadArtifact', () => {
  it('prefers stored content, falls back to metadata JSON, else null', () => {
    const base = { id: 'a1', name: 'notes.md', content_type: 'text/markdown', size_bytes: 10, version: 1, created_at: '2026-12-05T00:00:00Z' }
    expect(artifactContent({ ...base, artifact_metadata: { content: '# Hi' } })).toBe('# Hi')
    expect(artifactContent({ ...base, artifact_metadata: { key: 'value' } })).toBe('{\n  "key": "value"\n}')
    expect(artifactContent({ ...base, artifact_metadata: null })).toBeNull()
    expect(artifactContent({ ...base })).toBeNull()
  })

  it('downloads the content as a file named after the artifact', () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const origCreateObjectURL = URL.createObjectURL
    const origRevoke = URL.revokeObjectURL
    URL.createObjectURL = () => 'blob:fake'
    URL.revokeObjectURL = () => {}
    try {
      downloadArtifact({ id: 'a1', name: 'notes.md', content_type: 'text/markdown', size_bytes: 10, version: 1, created_at: '2026-12-05T00:00:00Z', artifact_metadata: { content: '# Hi' } })
      expect(clickSpy).toHaveBeenCalledTimes(1)
    } finally {
      clickSpy.mockRestore()
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevoke
    }
  })

  it('does nothing when there is no stored content', () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      downloadArtifact({ id: 'a1', name: 'empty.bin', content_type: 'application/octet-stream', size_bytes: 0, version: 1, created_at: '2026-12-05T00:00:00Z', artifact_metadata: null })
      expect(clickSpy).not.toHaveBeenCalled()
    } finally {
      clickSpy.mockRestore()
    }
  })
})
