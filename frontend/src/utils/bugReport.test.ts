import { describe, expect, it } from 'vitest'
import { buildBugReportBody, buildBugReportUrl, safePagePath } from './bugReport'

const ctx = {
  version: 'v0.4.20',
  page: '/agents',
  browser: 'TestBrowser/1.0',
  role: 'admin',
}

describe('bugReport', () => {
  it('strips ids and token-like segments from the page path', () => {
    expect(
      safePagePath('/workspaces/123e4567-e89b-12d3-a456-426614174000/agents'),
    ).toBe('/workspaces/:id/agents')
    expect(safePagePath('/invite/abcdefghijklmnopqrstuvwxyz012345')).toBe(
      '/invite/:id',
    )
    expect(safePagePath('/agents')).toBe('/agents')
  })

  it('body carries version, page, browser and role, nothing else', () => {
    const body = buildBugReportBody(ctx, 'It broke')
    expect(body).toContain('It broke')
    expect(body).toContain('- Version: v0.4.20')
    expect(body).toContain('- Page: /agents')
    expect(body).toContain('- Browser: TestBrowser/1.0')
    expect(body).toContain('- Workspace role: admin')
    expect(body).not.toMatch(/@|token|api[_-]?key|password/i)
  })

  it('url targets the GitHub new issue form with encoded body', () => {
    const url = buildBugReportUrl(ctx, 'Canvas went blank')
    expect(url.startsWith('https://github.com/bunnysayzz/AgentOS/issues/new?')).toBe(true)
    const parsed = new URL(url)
    expect(parsed.searchParams.get('title')).toContain('Canvas went blank')
    expect(parsed.searchParams.get('body')).toContain('v0.4.20')
  })
})
