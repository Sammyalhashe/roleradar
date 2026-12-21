import { render, screen, waitFor, within } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'
import { ui } from '../lib/ui.svelte'

const baseResume = {
  id: 1,
  label: 'Systems',
  filename: 'cv.md',
  file_type: 'md',
  content_hash: 'h',
  track_tags: [],
  standing_context: '',
  learned_preferences: '- Likes infra roles',
  preferences_updated_at: '2026-01-02T00:00:00Z',
  feedback_count: 3,
  tab_order: 0,
  active: true,
  stale_ranking_count: 0,
  has_cover_letter_sample: false,
  cover_letter_sample_filename: null,
  cover_letter_sample_preview: '',
  created_at: '',
  updated_at: '',
}

const baseJob = {
  id: 7,
  company_id: null,
  company_name: 'Acme',
  source: 'greenhouse',
  canonical_url: 'https://acme.example/7',
  title: 'C++ Engineer',
  location: 'NYC',
  work_mode: 'remote',
  salary_text: null,
  salary_min: null,
  salary_max: null,
  tech_keywords: [],
  posted_at: null,
  prefilter_passed: true,
  prefilter_reason: null,
  prefilter_override: false,
  first_seen_at: '2026-01-01T00:00:00Z',
  status: 'unreviewed',
  ranking: null,
  description: '',
  feedback: null,
  feedback_note: null,
}

type Call = { method: string; url: string; body: unknown }
let calls: Call[]
let resume: typeof baseResume
let job: Omit<typeof baseJob, 'feedback' | 'feedback_note'> & { feedback: string | null; feedback_note: string | null }

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split('?')[0]!
      const method = init?.method ?? 'GET'
      if (method !== 'GET') {
        const body = init?.body ? JSON.parse(String(init.body)) : null
        calls.push({ method, url: path, body })
        if (path.endsWith('/feedback')) {
          job = { ...job, feedback: body.rating, feedback_note: body.rating ? body.comment : null }
          return new Response(JSON.stringify(job))
        }
        if (path.endsWith('/preferences/refresh')) {
          resume = { ...resume, learned_preferences: '- Avoids sales roles', feedback_count: 0 }
          return new Response(JSON.stringify(resume))
        }
        if (method === 'PATCH') {
          resume = { ...resume, ...body }
          return new Response(JSON.stringify(resume))
        }
      }
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 1, ranked: 0, pool: 1, items: [job] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/prep': null,
        '/api/resumes/1/jobs/7/cover-letter': null,
        '/api/resumes/1/jobs/7/apply-kit': null,
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

beforeEach(() => {
  localStorage.clear()
  calls = []
  resume = { ...baseResume }
  job = { ...baseJob }
  stubApi()
})
afterEach(() => {
  ui.selectedJobId = null
  ui.closeModal()
  vi.unstubAllGlobals()
})

describe('job feedback in the drawer', () => {
  async function openDrawer() {
    ui.activeResumeId = 1
    ui.selectedJobId = 7
    render(App)
    return screen.findByTestId('job-feedback')
  }

  it('starts unrated with Save disabled', async () => {
    await openDrawer()
    expect(screen.getByTestId('job-feedback-up')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('job-feedback-down')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('job-feedback-save')).toBeDisabled()
  })

  it('saves a rating with its reason', async () => {
    await openDrawer()
    await userEvent.click(screen.getByTestId('job-feedback-down'))
    await userEvent.type(screen.getByTestId('job-feedback-note'), 'Pure sales role')
    await userEvent.click(screen.getByTestId('job-feedback-save'))

    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0]).toMatchObject({
      method: 'PUT',
      url: '/api/resumes/1/jobs/7/feedback',
      body: { rating: 'down', comment: 'Pure sales role' },
    })
    await waitFor(() => expect(screen.getByTestId('job-feedback-down')).toHaveAttribute('aria-pressed', 'true'))
  })

  it('shows an existing rating and comment on reopen, and clears it by toggling off', async () => {
    job = { ...job, feedback: 'up', feedback_note: 'Great team' }
    await openDrawer()
    expect(screen.getByTestId('job-feedback-up')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('job-feedback-note')).toHaveValue('Great team')

    await userEvent.click(screen.getByTestId('job-feedback-up'))
    await userEvent.click(screen.getByTestId('job-feedback-save'))

    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0]).toMatchObject({ method: 'PUT', body: { rating: null } })
  })

  it('links to what the resume has learned', async () => {
    await openDrawer()
    await userEvent.click(screen.getByTestId('job-feedback-learned-link'))

    expect(ui.openModal).toBe('resume-edit')
    expect(await screen.findByTestId('edit-learned-preferences')).toBeInTheDocument()
  })

  it('does not touch the workflow status when rating', async () => {
    await openDrawer()
    await userEvent.click(screen.getByTestId('job-feedback-up'))
    await userEvent.click(screen.getByTestId('job-feedback-save'))
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls.some((call) => call.url.endsWith('/status'))).toBe(false)
  })
})

describe('feedback marker in the job table', () => {
  it('marks rated jobs only', async () => {
    job = { ...job, feedback: 'down', feedback_note: null }
    ui.activeResumeId = 1
    render(App)
    const row = await screen.findByTestId('job-row')
    expect(within(row).getByTestId('job-feedback-marker')).toHaveTextContent('👎')
  })

  it('shows no marker for unrated jobs', async () => {
    ui.activeResumeId = 1
    render(App)
    const row = await screen.findByTestId('job-row')
    expect(within(row).queryByTestId('job-feedback-marker')).not.toBeInTheDocument()
  })
})

describe('learned preferences in the resume editor', () => {
  async function openEditor() {
    ui.activeResumeId = 1
    render(App)
    await screen.findByTestId('job-row')
    ui.show('resume-edit')
    return screen.findByTestId('edit-learned-preferences')
  }

  it('shows the note, the pending ratings count and the last update', async () => {
    const note = await openEditor()
    expect(note).toHaveValue('- Likes infra roles')
    expect(screen.getByTestId('edit-feedback-count')).toHaveTextContent('3 new ratings')
    expect(screen.getByTestId('edit-feedback-count')).toHaveTextContent('Updated')
  })

  it('refreshes the note from feedback', async () => {
    await openEditor()
    await userEvent.click(screen.getByTestId('edit-preferences-refresh'))

    await waitFor(() => expect(screen.getByTestId('edit-learned-preferences')).toHaveValue('- Avoids sales roles'))
    expect(calls).toEqual([{ method: 'POST', url: '/api/resumes/1/preferences/refresh', body: null }])
  })

  it('disables the update button when there are no new ratings', async () => {
    resume = { ...resume, feedback_count: 0 }
    await openEditor()
    expect(screen.getByTestId('edit-preferences-refresh')).toBeDisabled()
  })

  it('saves an edited note through the normal resume save', async () => {
    const note = await openEditor()
    await userEvent.clear(note)
    await userEvent.type(note, '- Only infra')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0]).toMatchObject({ method: 'PATCH', url: '/api/resumes/1', body: { learned_preferences: '- Only infra' } })
  })
})
