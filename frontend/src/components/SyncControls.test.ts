import { render, screen, waitFor } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'

const resume = {
  id: 1,
  label: 'Systems',
  filename: 'cv.md',
  file_type: 'md',
  content_hash: 'h',
  track_tags: [],
  standing_context: '',
  tab_order: 0,
  active: true,
  stale_ranking_count: 3,
  created_at: '',
  updated_at: '',
}

const baseRun = {
  id: 7,
  status: 'running',
  phase: 'ranking',
  progress_done: 2,
  progress_total: 10,
  stats: {},
  log: ['10:00:00 Ranking 10 job/resume pairs'],
  error: null,
  started_at: '2026-01-01T00:00:00Z',
  finished_at: null,
}

let latest: unknown = null
let startSyncResponse: Response

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split('?')[0]!
      if (path === '/api/sync' && init?.method === 'POST') return startSyncResponse
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 0, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': latest,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 0, items: [] },
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

describe('sync controls', () => {
  beforeEach(() => {
    localStorage.clear()
    latest = null
    startSyncResponse = new Response(JSON.stringify({ detail: 'Sync run 7 is already in progress' }), { status: 409 })
    stubApi()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('shows the start error next to Re-rank when a sync is already running', async () => {
    render(App)
    await userEvent.click(await screen.findByRole('button', { name: 'Re-rank' }))

    expect(await screen.findByTestId('rerank-error')).toHaveTextContent('Sync run 7 is already in progress')
  })

  const creditRefusal = 'Venice balance is $0.12, below the $0.50 minimum. Add credits or run a scrape-only sync.'

  it('shows the credit refusal (402) next to Re-rank', async () => {
    startSyncResponse = new Response(JSON.stringify({ detail: creditRefusal }), { status: 402 })
    render(App)
    await userEvent.click(await screen.findByRole('button', { name: 'Re-rank' }))

    expect(await screen.findByTestId('rerank-error')).toHaveTextContent(creditRefusal)
  })

  it('shows the credit refusal (402) next to the sync button', async () => {
    startSyncResponse = new Response(JSON.stringify({ detail: creditRefusal }), { status: 402 })
    render(App)
    await userEvent.click(await screen.findByTestId('sync-btn'))

    expect(await screen.findByRole('alert')).toHaveTextContent(creditRefusal)
  })

  it('offers Cancel without opening the log while a sync runs, and not otherwise', async () => {
    latest = baseRun
    render(App)
    const cancel = await screen.findByTestId('sync-cancel')
    expect(cancel).toBeVisible()
    expect(screen.queryByText('no log output yet')).not.toBeInTheDocument()
  })

  it('hides Cancel when idle', async () => {
    render(App)
    await screen.findByTestId('sync-status')
    expect(screen.queryByTestId('sync-cancel')).not.toBeInTheDocument()
  })

  it('styles the status as a button with a caret that toggles the log and its usage line', async () => {
    latest = { ...baseRun, status: 'succeeded', phase: 'done', log: ['10:05:00 Sync complete', '10:05:00 AI usage: 12 calls, 1.0k input / 100 output tokens'] }
    render(App)
    const toggle = await screen.findByTestId('sync-toggle')
    expect(toggle).toHaveClass('btn')
    expect(toggle).toHaveTextContent('▾')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')

    await userEvent.click(toggle)

    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(await screen.findByText(/AI usage: 12 calls/)).toBeInTheDocument()
  })

  it('shows a failed run with the first line of its error in red', async () => {
    latest = {
      ...baseRun,
      status: 'failed',
      phase: 'done',
      error: 'Ranking stopped: Venice: HTTP 402 insufficient balance (add credits at the provider)\nsecond line',
    }
    render(App)

    const status = await screen.findByTestId('sync-status')
    await waitFor(() => expect(status).toHaveTextContent(/^failed: Ranking stopped: Venice: HTTP 402/))
    expect(status).not.toHaveTextContent('second line')
    expect(status).toHaveClass('text-red-500')
  })
})
