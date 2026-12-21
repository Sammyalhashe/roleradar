import { render, screen, waitFor } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'
import { ui } from '../lib/ui.svelte'

const savedProvider = {
  id: 3,
  type: 'local',
  name: 'Mock',
  base_url: 'http://x/v1',
  model: 'main',
  rank_model: 'fast',
  review_model: null,
  writing_model: null,
  web_search: false,
  timeout_s: 120,
  concurrency: 4,
  extra: {},
  api_key_masked: null,
  is_active: true,
  last_test_ok: null,
  last_test_message: null,
}

type Call = { method: string; url: string; body: Record<string, unknown> | null }
let calls: Call[]

beforeEach(() => {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      const body = init?.body ? JSON.parse(String(init.body)) : null
      if (method === 'PATCH') {
        calls.push({ method, url, body })
        return new Response(JSON.stringify({ ...savedProvider, ...body }))
      }
      const routes: Record<string, unknown> = {
        '/api/providers': [savedProvider],
        '/api/providers/types': [
          { type: 'local', display_name: 'Local', default_base_url: null, default_model: null, requires_api_key: false, supports_web_search: false, available: true },
        ],
        '/api/settings': { comp_baseline: 250000 },
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 0, job_count: 0, company_count: 0, current_sync: null },
        '/api/resumes': [],
        '/api/sync/latest': null,
        '/api/companies': [],
      }
      return url in routes ? new Response(JSON.stringify(routes[url])) : new Response('{}', { status: 404 })
    }),
  )
})
afterEach(() => {
  ui.closeModal()
  vi.unstubAllGlobals()
})

function renderForm() {
  render(App)
  ui.show('provider')
}

describe('per-task model fields', () => {
  it('labels the three optional models and warns that the ranking model re-ranks', async () => {
    renderForm()

    expect(await screen.findByLabelText('Ranking model (blank = main model)')).toHaveValue('fast')
    expect(screen.getByLabelText('Review model (blank = off)')).toHaveValue('')
    expect(screen.getByLabelText('Writing model (blank = main model)')).toHaveValue('')
    expect(screen.getByTestId('provider-task-models-hint')).toHaveTextContent(/re-rank/i)
  })

  it('saves edited task models and sends blanks as null', async () => {
    renderForm()
    const review = await screen.findByLabelText('Review model (blank = off)')
    await userEvent.type(review, 'claude-sonnet-5-5')
    await userEvent.clear(screen.getByLabelText('Ranking model (blank = main model)'))
    await userEvent.click(screen.getByTestId('provider-save-btn'))

    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0]).toMatchObject({
      method: 'PATCH',
      url: '/api/providers/3',
      body: { rank_model: null, review_model: 'claude-sonnet-5-5', writing_model: null },
    })
  })
})

describe('subscription sign-in', () => {
  const subscription = (type: 'codex_cli' | 'claude_cli') => ({
    ...savedProvider,
    type,
    name: type === 'codex_cli' ? 'ChatGPT subscription (Codex)' : 'Claude subscription (Claude Code)',
    base_url: null,
  })
  const codexLogin = { status: 'pending', signed_in: false, url: 'https://auth.openai.com/codex/device', user_code: 'F5YG-OQMQM', needs_code: false }
  const claudeLogin = { status: 'pending', signed_in: false, url: 'https://claude.com/cai/oauth/authorize?code=true', user_code: null, needs_code: true }
  const signedOut = { status: 'idle', signed_in: false, url: null, user_code: null, needs_code: false }
  const signedIn = { status: 'done', signed_in: true, url: null, user_code: null, needs_code: false }

  function serveSubscription(type: 'codex_cli' | 'claude_cli', states: { start: unknown; polls: unknown[]; code?: unknown }) {
    const polls = [...states.polls]
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? 'GET'
        const body = init?.body ? JSON.parse(String(init.body)) : null
        calls.push({ method, url, body })
        const json = (value: unknown) => new Response(JSON.stringify(value))
        if (url === '/api/providers/3/login' && method === 'POST') return json(states.start)
        if (url === '/api/providers/3/login/code') return json(states.code)
        if (url === '/api/providers/3/login' && method === 'DELETE') return new Response(null, { status: 204 })
        if (url === '/api/providers/3/login') return json(polls.length > 1 ? polls.shift() : polls[0])
        const routes: Record<string, unknown> = {
          '/api/me': { email: 'kid@example.com', name: '', is_admin: false },
          '/api/providers': [subscription(type)],
          '/api/providers/types': [
            { type, display_name: subscription(type).name, default_base_url: null, default_model: null, requires_api_key: false, supports_web_search: true, available: true, admin_only: false },
          ],
          '/api/settings': { comp_baseline: 250000 },
          '/api/status': { ai_configured: true, active_provider: null, resume_count: 0, job_count: 0, company_count: 0, current_sync: null },
          '/api/resumes': [],
          '/api/sync/latest': null,
          '/api/companies': [],
        }
        return url in routes ? json(routes[url]) : new Response('{}', { status: 404 })
      }),
    )
  }

  it('offers Sign in for a saved subscription provider and no API key field', async () => {
    serveSubscription('codex_cli', { start: codexLogin, polls: [signedOut] })
    renderForm()

    expect(await screen.findByTestId('provider-signin-btn')).toBeInTheDocument()
    expect(screen.queryByTestId('provider-api-key')).not.toBeInTheDocument()
    expect(screen.getByTestId('provider-signin-status')).toHaveTextContent('Not signed in')
  })

  it('shows the Codex link and code, then flips to signed in once approved', async () => {
    serveSubscription('codex_cli', { start: codexLogin, polls: [signedOut, codexLogin, signedIn] })
    renderForm()

    await userEvent.click(await screen.findByTestId('provider-signin-btn'))

    expect(await screen.findByTestId('provider-signin-code')).toHaveTextContent('F5YG-OQMQM')
    expect(screen.getByRole('link', { name: /auth\.openai\.com\/codex\/device/ })).toHaveAttribute('href', 'https://auth.openai.com/codex/device')
    expect(screen.queryByTestId('provider-signin-paste')).not.toBeInTheDocument()
    expect(await screen.findByTestId('provider-signout-btn', undefined, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByTestId('provider-signin-status')).toHaveTextContent('Signed in')
  })

  it('asks Claude users to paste the code and sends it', async () => {
    serveSubscription('claude_cli', { start: claudeLogin, polls: [signedOut, claudeLogin], code: signedIn })
    renderForm()

    await userEvent.click(await screen.findByTestId('provider-signin-btn'))
    expect(screen.queryByTestId('provider-signin-code')).not.toBeInTheDocument()
    await userEvent.type(await screen.findByLabelText('Paste the code from claude.ai'), 'good-code')
    await userEvent.click(screen.getByTestId('provider-signin-submit'))

    expect(await screen.findByTestId('provider-signout-btn')).toBeInTheDocument()
    expect(calls).toContainEqual({ method: 'POST', url: '/api/providers/3/login/code', body: { code: 'good-code' } })
  })

  it('signs out through the API', async () => {
    serveSubscription('codex_cli', { start: codexLogin, polls: [signedIn] })
    renderForm()
    vi.stubGlobal('confirm', () => true)

    await userEvent.click(await screen.findByTestId('provider-signout-btn'))

    await waitFor(() => expect(calls).toContainEqual({ method: 'DELETE', url: '/api/providers/3/login', body: null }))
  })
})
