import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Sidebar from './Sidebar'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
  fetchDemoWorkspace: vi.fn(),
}))

import api from '@/services/api'
import { fetchSetupStatus, fetchDemoWorkspace } from '@/services/demo'
import { useAuthStore } from '@/stores/authStore'
import { useUIStore } from '@/stores/uiStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { keys } from '@/api/keys'

// No retry delay in tests: the query-level retry would otherwise
// schedule the second attempt at the default 1000ms, exactly when
// findByRole below times out.
const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}</div>
}

function renderSidebar(initialPath = '/agents') {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <QueryClientProvider client={queryClient}>
        <LocationDisplay />
        <Sidebar />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Sidebar brand link', () => {
  beforeEach(() => {
    // The sidebar switcher tests simulate a signed-in user: the workspace
    // list query is signed-in only (guests never fire it), so the auth
    // store must say so or the list never loads.
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
      signedInAt: Date.now(),
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: [] })
    ;(fetchSetupStatus as any).mockResolvedValue({ instance_name: 'AgentOS', instance_tagline: '' })
    // Demo mode off for this test, so no demo workspace merges in.
    ;(fetchDemoWorkspace as any).mockRejectedValue({ response: { status: 403 } })
  })

  it('links the AgentOS brand home and clicking it navigates to /', async () => {
    const user = userEvent.setup()
    renderSidebar()

    const brandLink = await screen.findByRole('link', { name: /AgentOS studio/ })
    expect(brandLink).toHaveAttribute('href', '/')
    expect(screen.getByTestId('location')).toHaveTextContent('/agents')

    await user.click(brandLink)

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent(/^\/$/)
    })
  })

  it('has a Workflows entry in the Build section, directly below Orchestrators', async () => {
    // Restored: the Workflows entry lives in Build, right under
    // Orchestrators, and links to /workflows.
    renderSidebar()

    const workflows = await screen.findByRole('link', { name: 'Workflows' })
    expect(workflows).toHaveAttribute('href', '/workflows')
    const links = screen.getAllByRole('link').map((l) => l.textContent)
    expect(links.indexOf('Workflows')).toBe(links.indexOf('Orchestrators') + 1)
  })

  it('has a Members entry directly below Invites, linking to /members', async () => {
    renderSidebar()

    const members = await screen.findByRole('link', { name: 'Members' })
    expect(members).toHaveAttribute('href', '/members')
    const links = screen.getAllByRole('link').map((l) => l.textContent)
    expect(links.indexOf('Members')).toBe(links.indexOf('Invites') + 1)
    // Build order is untouched.
    const build = ['Agents', 'Agent Teams', 'Orchestrators', 'Workflows', 'Prompts', 'Tools', 'MCP', 'Connectors']
    const positions = build.map((label) => links.indexOf(label))
    expect(positions).toEqual([...positions].sort((a, b) => a - b))
    expect(positions.every((pos) => pos >= 0)).toBe(true)
  })

  it('hides Members for guests', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    renderSidebar()

    await screen.findByText('Dashboard')
    expect(screen.queryByRole('link', { name: 'Members' })).not.toBeInTheDocument()
  })

  it('switcher dropdown has New workspace and View all, and switching stays on the same page', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [
        { id: 'ws-1', name: 'Alpha' },
        { id: 'ws-2', name: 'Beta' },
      ],
    })
    const user = userEvent.setup()
    renderSidebar()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('New workspace')).toBeInTheDocument()
    expect(screen.getByText('View all workspaces')).toBeInTheDocument()

    await user.click(await screen.findByText('Beta'))
    // Staying put: the page was /agents, switching workspace must not
    // drop the user on the dashboard.
    await waitFor(() => {
      expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-2')
    })
    expect(screen.getByTestId('location')).toHaveTextContent('/agents')

    // Gear appears once a workspace is selected and opens its
    // management page.
    const gear = await screen.findByRole('button', { name: /workspace members & details/i })
    await user.click(gear)
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/workspaces/ws-2')
    })
  })

  it('hides New workspace for a guest, but keeps View all workspaces', async () => {
    // Guests see demo only: no workspace creation anywhere.
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    useWorkspaceStore.getState().clearSelectedWorkspace()
    queryClient.setQueryData(keys.demoWorkspace, {
      id: 'demo-1', name: 'Demo Workspace', slug: 'demo', is_demo: true,
      counts: { agents: 4, workflows: 3, prompts: 3, tools: 5, memory_entries: 3, artifacts: 1 },
      published_agents: [],
    })
    const user = userEvent.setup()
    renderSidebar()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    expect(await screen.findByText('Demo Workspace')).toBeInTheDocument()
    expect(screen.queryByText('New workspace')).not.toBeInTheDocument()
    expect(screen.getByText('View all workspaces')).toBeInTheDocument()
    // No workspace gear for guests: it opened the management page
    // (invite, rename save, danger zone) that guests cannot use.
    expect(screen.queryByRole('button', { name: /workspace members & details/i })).not.toBeInTheDocument()
    // Sign-in is a normal 36px button, not an oversized pill.
    expect(screen.getByRole('link', { name: /sign in/i })).toHaveClass('h-9')
  })

  it('hides the eight sign-in-only entries for guests', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    renderSidebar()

    await screen.findByText('Dashboard')
    for (const label of ['Evaluations', 'A/B Testing', 'Infrastructure', 'Webhook Debugger', 'Budget', 'Providers', 'Secrets', 'Keys & Secrets']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }
    // Guest-visible entries stay: the sidebar is not empty for guests.
    expect(screen.getByText('Playground')).toBeInTheDocument()
    expect(screen.getByText('Agents')).toBeInTheDocument()
  })

  it('shows the eight sign-in-only entries for signed-in users', async () => {
    // Advanced entries only sit in their sections once the workspace
    // has its first agent, so seed one agent for the sidebar query.
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    ;(api.get as any).mockImplementation((url: string) =>
      url.includes('/agents/')
        ? Promise.resolve({ data: [{ id: 'a-1', name: 'Agent' }] })
        : Promise.resolve({ data: [] }),
    )
    renderSidebar()

    await screen.findByText('Dashboard')
    // The advanced entries only appear once the agents query resolves:
    // wait for the first one instead of racing it.
    expect(await screen.findByText('Evaluations')).toBeInTheDocument()
    for (const label of ['A/B Testing', 'Infrastructure', 'Webhook Debugger', 'Budget', 'Providers', 'Secrets', 'Keys & Secrets']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
  })

  it('hides advanced entries under More until the workspace has its first agent', async () => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    ;(api.get as any).mockImplementation(() => Promise.resolve({ data: [] }))
    const user = userEvent.setup()
    renderSidebar()

    await screen.findByText('Dashboard')
    // Evaluations is a normal Test & Ship entry now, visible before the
    // first agent exists instead of buried under More.
    expect(screen.getByText('Evaluations')).toBeInTheDocument()
    for (const label of ['A/B Testing', 'Infrastructure', 'Webhook Debugger', 'Graphs']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument()
    }
    // One More toggle holds them all, collapsed by default.
    await user.click(screen.getByRole('button', { name: /^more$/i }))
    for (const label of ['A/B Testing', 'Infrastructure', 'Webhook Debugger', 'Graphs']) {
      expect(await screen.findByText(label)).toBeInTheDocument()
    }
  })

  it('highlights Agents on an agent detail page, not a neighbour entry', async () => {
    renderSidebar('/agents/a-1')

    const agents = await screen.findByRole('link', { name: 'Agents' })
    expect(agents).toHaveClass('nav-active')
    expect(agents).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: 'Orchestrators' })).not.toHaveClass('nav-active')
  })

  it('highlights Dashboard on /, not the previous page', async () => {
    // B6 retest: returning to the Dashboard left Prompts highlighted
    // alongside it. The logo links home to /, and / matched no sidebar
    // entry, so the highlight could only come from the page left behind.
    renderSidebar('/')

    const dashboard = await screen.findByRole('link', { name: 'Dashboard' })
    expect(dashboard).toHaveClass('nav-active')
    expect(screen.getByRole('link', { name: 'Prompts' })).not.toHaveClass('nav-active')
  })

  it('highlights Workflows on workflow pages', async () => {
    // The Workflows entry is back in the sidebar, so a workflow page
    // highlights it like any other section page.
    renderSidebar('/workflows/wf-1')

    const workflows = await screen.findByRole('link', { name: 'Workflows' })
    expect(workflows).toHaveClass('nav-active')
    expect(workflows).toHaveAttribute('aria-current', 'page')
  })

  it('highlights Workflows on workspace-scoped workflow pages', async () => {
    renderSidebar('/workspaces/ws-1/workflows/wf-1')

    const workflows = await screen.findByRole('link', { name: 'Workflows' })
    // nav-active comes from the sidebar's own segment match; aria-current
    // is left to NavLink, which only matches unscoped paths, so it stays
    // unset here. Same as any other entry on a workspace-scoped page.
    expect(workflows).toHaveClass('nav-active')
  })

  it('active highlight swaps instantly, no colour fade (#467)', async () => {
    renderSidebar('/logs')
    const logs = await screen.findByRole('link', { name: 'Logs' })
    expect(logs).toHaveClass('nav-active')
    // A colour transition left the previous page black and the
    // current page grey mid-navigation.
    expect(logs.className).not.toContain('transition-colors')
    expect(logs.className).not.toContain('transition-all')
    expect(screen.getByRole('link', { name: 'Telemetry' })).not.toHaveClass('nav-active')
  })

  it('switcher dropdown is a solid panel, not glass', async () => {
    // Regression: the dropdown used glass-panel, 50% transparent in
    // dark mode, so page content showed through it. Floating surfaces
    // must be opaque in both themes.
    // The earlier test selected a workspace and the store persists it,
    // so reset the selection or the switcher button is named after it
    // instead of 'Select workspace'.
    useWorkspaceStore.getState().clearSelectedWorkspace()
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-1', name: 'Alpha' }],
    })
    const user = userEvent.setup()
    renderSidebar()

    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    const menu = await screen.findByText('New workspace')
    const panel = menu.closest('div[class*="solid-panel"]')
    expect(panel).not.toBeNull()
    expect(panel!.className).not.toContain('glass-panel')
  })

  it('collapsed sidebar keeps section labels in place (invisible, not unmounted)', async () => {
    // Regression (launch issue 27): collapsing unmounted the section
    // labels and the search trigger, so every nav row below shifted
    // up and a click aimed at Memory opened Orchestrators instead.
    // Labels stay in the DOM now, just invisible, so rows never move.
    useUIStore.setState({ sidebarCollapsed: true })
    try {
      renderSidebar()

      await screen.findByRole('link', { name: 'Agents' })
      for (const label of ['Overview', 'Build', 'Data', 'Test & Ship', 'Access']) {
        expect(screen.getByText(label)).toHaveClass('invisible')
      }
      // Icon-only links keep a name and a hover tooltip, so aiming at
      // one icon can never silently land on its neighbour.
      const memory = screen.getByRole('link', { name: 'Memory' })
      expect(memory).toHaveAttribute('title', 'Memory')
      expect(memory).toHaveAttribute('href', '/memory')
      // Fixed row height in both states: expanded rows measure the
      // 13px label, collapsed rows only the 18px icon.
      expect(memory).toHaveClass('h-9')
      expect(screen.getByRole('link', { name: 'Orchestrators' })).toHaveClass('h-9')
      expect(screen.getByRole('button', { name: 'More' })).toHaveClass('h-9')
      expect(screen.getByRole('button', { name: 'Search' })).toBeInTheDocument()
    } finally {
      useUIStore.setState({ sidebarCollapsed: false })
    }
  })

  it('scrolls only the nav container to the active entry (#437)', async () => {
    // In a short window the active entry can sit below the fold.
    // Navigation scrolls the nav container itself, never
    // scrollIntoView: that scrolled every ancestor (the aside and
    // the page), hid the top entries, and matched the footer
    // Settings button too.
    const scrollSpy = vi.fn()
    Element.prototype.scrollIntoView = scrollSpy as unknown as typeof Element.prototype.scrollIntoView
    renderSidebar('/providers')

    const providers = await screen.findByRole('link', { name: 'Providers' })
    expect(providers).toHaveClass('nav-active')
    expect(scrollSpy).not.toHaveBeenCalled()
    // One scroller only: the aside clips, the nav scrolls, and the
    // footer stays a fixed row below it.
    const aside = providers.closest('aside')
    expect(aside).toHaveClass('overflow-hidden')
    expect(providers.closest('nav')).toHaveClass('overflow-y-auto')
    expect(screen.getByRole('button', { name: 'Settings' }).closest('nav')).toBeNull()
  })

  it('section labels are visible when the sidebar is expanded', async () => {
    renderSidebar()

    await screen.findByRole('link', { name: 'Agents' })
    expect(screen.getByText('Build')).not.toHaveClass('invisible')
    expect(screen.getByRole('link', { name: 'Memory' })).toHaveAttribute('title', 'Memory')
  })

  it('switcher shows a loading state instead of vanishing while the list loads', async () => {
    // Regression: with no selection and an empty list the sidebar
    // switcher returned null, so a fresh sign-in lost the workspace
    // control from the header entirely while the list was loading.
    useWorkspaceStore.getState().clearSelectedWorkspace()
    ;(api.get as any).mockImplementation(() => new Promise(() => {}))
    renderSidebar()

    expect(screen.getByRole('button', { name: /loading workspaces/i })).toBeInTheDocument()
  })

  it('switcher shows a retry button when the list fails, and retrying loads the list', async () => {
    useWorkspaceStore.getState().clearSelectedWorkspace()
    // Persistent rejection, not Once mocks: a queued Once rejection
    // left over from a failed attempt would leak into the next test.
    ;(api.get as any).mockRejectedValue(new Error('boom'))
    const user = userEvent.setup()
    renderSidebar()

    const retry = await screen.findByRole('button', { name: /workspaces unavailable/i })
    ;(api.get as any).mockResolvedValue({ data: [{ id: 'ws-1', name: 'Alpha' }] })
    await user.click(retry)
    expect(await screen.findByRole('button', { name: /select workspace/i })).toBeInTheDocument()
  })
  it('has an Approvals entry with a pending count badge (#426)', async () => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws-1/approvals') {
        return Promise.resolve({ data: { items: [], counts: { total: 3 }, total: 3 } })
      }
      return Promise.resolve({ data: [] })
    })
    renderSidebar()
    const approvals = await screen.findByRole('link', { name: 'Approvals' })
    expect(approvals).toHaveAttribute('href', '/approvals')
    expect(await screen.findByTestId('approvals-badge')).toHaveTextContent('3')
  })

  it('hides Approvals for guests (#426)', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    renderSidebar()
    await screen.findByText('Dashboard')
    expect(screen.queryByRole('link', { name: 'Approvals' })).not.toBeInTheDocument()
  })
  it('Agents, Agent Teams, Orchestrators and Admin have distinct icons (#519)', async () => {
    useAuthStore.setState({
      user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User', isSuperuser: true } as never,
    })
    renderSidebar()
    const glyph = async (name: string) =>
      (await screen.findByRole('link', { name })).querySelector('svg')?.innerHTML
    const glyphs = [
      await glyph('Agents'),
      await glyph('Agent Teams'),
      await glyph('Orchestrators'),
      await glyph('Approvals'),
      await glyph('Admin'),
    ]
    expect(glyphs.every(Boolean)).toBe(true)
    expect(new Set(glyphs).size).toBe(glyphs.length)
  })

  it('no More below pill anywhere near the nav labels (#526)', async () => {
    renderSidebar()
    const agents = await screen.findByRole('link', { name: 'Agents' })
    const nav = agents.closest('nav')!
    // The pill is gone entirely: even in a reserved slot it sat
    // flush against the half-clipped bottom label mid-scroll and
    // read as covering it. The visible scrollbar is the cue.
    expect(screen.queryByTestId('sidebar-scroll-hint')).not.toBeInTheDocument()
    expect(screen.queryByTestId('sidebar-scroll-hint-slot')).not.toBeInTheDocument()
    expect(screen.queryByText('More below')).not.toBeInTheDocument()
    // Scroll anchoring off, so content height changes as queries
    // resolve cannot shift the nav between pages.
    expect(nav.className).toContain('[overflow-anchor:none]')
    expect(nav.className).toContain('[scrollbar-gutter:stable]')
  })

  it('Artifacts and Trash have distinct icons, footer in flow below nav (#534)', async () => {
    renderSidebar()
    const artifacts = await screen.findByRole('link', { name: 'Artifacts' })
    const trash = await screen.findByRole('link', { name: 'Trash' })
    const aGlyph = artifacts.querySelector('svg')?.innerHTML
    const tGlyph = trash.querySelector('svg')?.innerHTML
    expect(aGlyph).toBeTruthy()
    expect(tGlyph).toBeTruthy()
    expect(aGlyph).not.toBe(tGlyph)
    // Footer is a sibling after the scrolling nav, never inside or
    // over it, and caps its height on short windows.
    const nav = screen.getByTestId('sidebar-nav')
    const footer = screen.getByTestId('sidebar-footer')
    expect(nav.contains(footer)).toBe(false)
    expect(nav.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(footer.className).toContain('max-h-[45dvh]')
    expect(nav.className).toContain('sidebar-nav')
  })

  it('guest box hides on short windows by height, not width (#534)', async () => {
    useAuthStore.setState({
      accessToken: null, refreshToken: null, user: null,
      isAuthenticated: false, justSignedIn: false, signedInAt: null,
    })
    renderSidebar()
    const box = await screen.findByTestId('sidebar-guest-box')
    expect(box.className).toContain('[@media(max-height:700px)]:hidden')
    expect(box.className).not.toContain('max-[700px]:hidden')
    // In flow inside the footer, not overlaying the nav.
    expect(screen.getByTestId('sidebar-footer').contains(box)).toBe(true)
    expect(screen.getByTestId('sidebar-nav').contains(box)).toBe(false)
  })

  it('nav bottom padding clears the pinned footer, fade cues more below (#549)', async () => {
    renderSidebar()
    const nav = await screen.findByTestId('sidebar-nav')
    // Last rows can scroll clear of the pinned footer/guest box.
    expect(nav.className).toContain('pb-10')
    expect(nav.className).toContain('[scroll-padding-bottom:2.5rem]')
    // jsdom has no layout: fake an overflowing nav, then scroll.
    Object.defineProperty(nav, 'scrollHeight', { value: 1200, configurable: true })
    Object.defineProperty(nav, 'clientHeight', { value: 500, configurable: true })
    nav.scrollTop = 0
    fireEvent.scroll(nav)
    expect(await screen.findByTestId('sidebar-nav-more-below')).toBeInTheDocument()
    // Scrolled to the end, the cue goes away.
    nav.scrollTop = 700
    fireEvent.scroll(nav)
    expect(screen.queryByTestId('sidebar-nav-more-below')).not.toBeInTheDocument()
  })

  it('restores the nav scroll position after a remount (#519)', async () => {
    const first = renderSidebar()
    const agents = await screen.findByRole('link', { name: 'Agents' })
    const nav = agents.closest('nav')!
    nav.scrollTop = 120
    fireEvent.scroll(nav)
    first.unmount()
    renderSidebar()
    const agentsAgain = await screen.findByRole('link', { name: 'Agents' })
    expect(agentsAgain.closest('nav')!.scrollTop).toBe(120)
  })

})
