import { describe, expect, it } from 'vitest'
import { IDLE_PRELOAD_PATHS, PATH_TO_PAGE, pageImporters, preloadPage } from './preloadPage'

describe('idle preload coverage', () => {
  it('warms every sidebar functionality, not just four pages', () => {
    for (const path of [
      '/agents', '/teams', '/orchestrators', '/workflows', '/prompts',
      '/tools', '/mcp', '/connectors', '/memory', '/artifacts',
      '/gallery', '/playground', '/providers', '/settings',
      '/evaluations', '/telemetry', '/budget', '/keys',
    ]) {
      expect(IDLE_PRELOAD_PATHS).toContain(path)
    }
    expect(new Set(IDLE_PRELOAD_PATHS).size).toBe(IDLE_PRELOAD_PATHS.length)
  })

  it('every idle path resolves to a real page importer', () => {
    for (const path of IDLE_PRELOAD_PATHS) {
      const page = PATH_TO_PAGE[path]
      expect(page, path).toBeTruthy()
      expect(typeof pageImporters[page]).toBe('function')
    }
  })

  it('unknown paths are a no-op, never a throw', async () => {
    await expect(preloadPage('/no-such-page')).resolves.toBeUndefined()
  })
})
