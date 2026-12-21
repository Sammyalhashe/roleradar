import { render, screen, waitFor, within } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'
import { ui } from '../lib/ui.svelte'

const providerTypes = [
  { type: 'local', display_name: 'Local', default_base_url: null, default_model: null, requires_api_key: false, supports_web_search: false, available: true, admin_only: true },
  { type: 'openrouter', display_name: 'OpenRouter', default_base_url: null, default_model: null, requires_api_key: true, supports_web_search: true, available: true, admin_only: false },
  { type: 'claude_cli', display_name: 'Claude subscription (Claude Code)', default_base_url: null, default_model: null, requires_api_key: false, supports_web_search: true, available: true, admin_only: true },
  { type: 'codex_cli', display_name: 'ChatGPT subscription (Codex)', default_base_url: null, default_model: null, requires_api_key: false, supports_web_search: true, available: true, admin_only: true },
]

type Call = { method: string; url: string }
let calls: Call[]

function serve({
  isAdmin,
  companies = [] as unknown[],
  types = providerTypes as unknown[],
}: {
  isAdmin: boolean
  companies?: unknown[]
  types?: unknown[]
}) {
  calls = []
  let followed = companies
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      calls.push({ method, url })
      if (method === 'POST' && url === '/api/companies/starter') {
        followed = [
          { id: 1, name: 'Jane Street', category: 'Prop', ats_type: 'greenhouse', slug: 'janestreet', careers_url: null, enabled: true, priority: 'normal', verify_status: 'ok', verify_note: null, last_verified_at: null, last_scraped_at: null, job_count: 0 },
        ]
        return new Response(JSON.stringify({ subscribed: 1 }))
      }
      const routes: Record<string, unknown> = {
        '/api/me': { email: isAdmin ? 'owner@example.com' : 'kid@example.com', name: '', is_admin: isAdmin },
        '/api/providers': [],
        '/api/providers/types': types,
        '/api/settings': { comp_baseline: 250000, prefilter_exclude_title_patterns: [], prefilter_target_locations: [] },
        '/api/admin/settings': { searxng_url: null, sync_interval_minutes: 30, discovery_interval_hours: 24, ashby_form_api: true },
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 0, company_count: followed.length, current_sync: null },
        '/api/resumes': [],
        '/api/sync/latest': null,
        '/api/companies': followed,
        '/api/applicant-profile': {},
      }
      if (url === '/api/admin/settings' && !isAdmin) return new Response('{"detail":"Admins only"}', { status: 403 })
      return url in routes ? new Response(JSON.stringify(routes[url])) : new Response('{}', { status: 404 })
    }),
  )
}

afterEach(() => {
  ui.closeModal()
  vi.unstubAllGlobals()
})

describe('admin-only sections', () => {
  it('shows the server settings and server-side providers to an admin', async () => {
    serve({ isAdmin: true })
    render(App)
    ui.show('provider')

    expect(await screen.findByTestId('system-settings')).toBeInTheDocument()
    expect(screen.getByLabelText('Sync interval (minutes)')).toHaveValue(30)
    const types = within(await screen.findByTestId('provider-type')).getAllByRole('option')
    expect(types.map((option) => option.getAttribute('value'))).toEqual(['local', 'openrouter', 'claude_cli', 'codex_cli'])
  })

  it('hides the server settings and server-side providers from everyone else', async () => {
    serve({ isAdmin: false })
    render(App)
    ui.show('provider')

    await screen.findByText('Your settings')
    const types = within(await screen.findByTestId('provider-type')).getAllByRole('option')
    expect(types.map((option) => option.getAttribute('value'))).toEqual(['openrouter'])
    expect(screen.queryByTestId('system-settings')).not.toBeInTheDocument()
    expect(calls.some((call) => call.url === '/api/admin/settings')).toBe(false)
  })

  it('offers the subscription providers to everyone when the server sandboxes them', async () => {
    const sandboxed = providerTypes.map((info) => ({ ...info, admin_only: (info as { type: string }).type === 'local' }))
    serve({ isAdmin: false, types: sandboxed })
    render(App)
    ui.show('provider')

    const types = within(await screen.findByTestId('provider-type')).getAllByRole('option')
    expect(types.map((option) => option.getAttribute('value'))).toEqual(['openrouter', 'claude_cli', 'codex_cli'])
  })

  it('shows who is signed in', async () => {
    serve({ isAdmin: false })
    render(App)
    expect((await screen.findAllByTestId('user-email'))[0]).toHaveTextContent('kid@example.com')
  })
})

describe('starter watchlist', () => {
  it('offers the starter list on an empty watchlist and subscribes to it', async () => {
    serve({ isAdmin: false })
    render(App)
    expect(await screen.findByTestId('onboarding-companies')).toBeInTheDocument()
    ui.show('watchlist')

    await userEvent.click(await screen.findByTestId('starter-watchlist-btn'))

    await waitFor(() => expect(screen.getByText('Jane Street')).toBeInTheDocument())
    expect(calls).toContainEqual({ method: 'POST', url: '/api/companies/starter' })
    expect(screen.queryByTestId('starter-watchlist-btn')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId('onboarding-companies')).not.toBeInTheDocument())
  })

  it('does not offer it once the user follows companies', async () => {
    serve({
      isAdmin: false,
      companies: [
        { id: 2, name: 'Acme', category: 'Mine', ats_type: 'lever', slug: 'acme', careers_url: null, enabled: true, priority: 'normal', verify_status: 'ok', verify_note: null, last_verified_at: null, last_scraped_at: null, job_count: 3 },
      ],
    })
    render(App)
    ui.show('watchlist')
    expect(await screen.findByText('Acme')).toBeInTheDocument()
    expect(screen.queryByTestId('starter-watchlist-btn')).not.toBeInTheDocument()
  })
})
