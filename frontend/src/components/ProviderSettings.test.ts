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
