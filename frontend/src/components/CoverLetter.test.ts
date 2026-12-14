import { render, screen, waitFor } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'
import { ui } from '../lib/ui.svelte'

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
  stale_ranking_count: 0,
  has_cover_letter_sample: false,
  cover_letter_sample_filename: null,
  cover_letter_sample_preview: '',
  created_at: '',
  updated_at: '',
}

const job = {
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
}

const letter = {
  id: 1,
  job_id: 7,
  resume_id: 1,
  status: 'ready',
  error: null,
  body: 'Dear Acme,\n\nHire me.',
  edited: false,
  instructions: null,
  provider: 'openai',
  model: 'm',
  stale: false,
  updated_at: '2026-01-01T00:00:00Z',
}

const LETTER_URL = '/api/resumes/1/jobs/7/cover-letter'
let current: unknown
let requests: { method: string; url: string; body: unknown }[]

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split('?')[0]!
      const method = init?.method ?? 'GET'
      if (path === LETTER_URL && method !== 'GET') {
        requests.push({ method, url, body: JSON.parse(String(init?.body ?? 'null')) })
        const body = (requests.at(-1)!.body ?? {}) as { body?: string }
        return new Response(JSON.stringify({ ...letter, ...(body.body ? { body: body.body, edited: true } : {}) }))
      }
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 0, items: [] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/prep': null,
        [LETTER_URL]: current,
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

async function openDrawer() {
  ui.activeResumeId = 1
  ui.selectedJobId = 7
  render(App)
  return screen.findByTestId('cover-letter-section')
}

describe('cover letter', () => {
  beforeEach(() => {
    localStorage.clear()
    current = letter
    resume.has_cover_letter_sample = false
    requests = []
    stubApi()
  })
  afterEach(() => {
    ui.selectedJobId = null
    vi.unstubAllGlobals()
  })

  it('offers to write a letter when none exists, and says whether a sample will be used', async () => {
    current = null
    await openDrawer()
    expect(await screen.findByTestId('cover-letter-start')).toBeEnabled()
    expect(screen.getByTestId('cover-letter-hint')).toHaveTextContent(/own style/i)
  })

  it('says the sample will be used when the resume has one', async () => {
    current = null
    resume.has_cover_letter_sample = true
    await openDrawer()
    expect(await screen.findByTestId('cover-letter-hint')).toHaveTextContent(/your sample/i)
  })

  it('keeps Save disabled until the text changes, then saves the new body', async () => {
    await openDrawer()
    const save = await screen.findByTestId('cover-letter-save')
    const body = screen.getByTestId('cover-letter-body')
    await waitFor(() => expect(body).toHaveValue(letter.body))
    expect(save).toBeDisabled()

    await userEvent.type(body, ' Thanks.')
    expect(save).toBeEnabled()
    await userEvent.click(save)

    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'PUT', body: { body: `${letter.body} Thanks.` } })
  })

  it('regenerates straight away when the letter has not been edited', async () => {
    await openDrawer()
    await userEvent.type(await screen.findByTestId('cover-letter-notes'), 'shorter')
    await userEvent.click(screen.getByTestId('cover-letter-regenerate'))

    expect(screen.queryByTestId('cover-letter-confirm')).not.toBeInTheDocument()
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'POST', body: { instructions: 'shorter', force: true } })
  })

  it('asks before regenerating an edited letter, and does nothing when cancelled', async () => {
    current = { ...letter, edited: true }
    await openDrawer()
    await userEvent.click(await screen.findByTestId('cover-letter-regenerate'))

    expect(screen.getByTestId('cover-letter-confirm')).toHaveTextContent(/edits/i)
    expect(requests).toHaveLength(0)
    await userEvent.click(screen.getByTestId('cover-letter-cancel'))
    expect(screen.queryByTestId('cover-letter-confirm')).not.toBeInTheDocument()
    expect(requests).toHaveLength(0)
  })

  it('regenerates an edited letter once confirmed', async () => {
    current = { ...letter, edited: true }
    await openDrawer()
    await userEvent.click(await screen.findByTestId('cover-letter-regenerate'))
    await userEvent.click(screen.getByTestId('cover-letter-confirm-yes'))

    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'POST', body: { force: true } })
  })

  it('also asks when there are unsaved changes in the box', async () => {
    await openDrawer()
    await userEvent.type(await screen.findByTestId('cover-letter-body'), '!')
    await userEvent.click(screen.getByTestId('cover-letter-regenerate'))
    expect(screen.getByTestId('cover-letter-confirm')).toBeInTheDocument()
  })

  it('links to both download formats and warns when the letter is stale', async () => {
    current = { ...letter, stale: true }
    await openDrawer()
    expect(await screen.findByTestId('cover-letter-docx')).toHaveAttribute('href', `${LETTER_URL}/download?format=docx`)
    expect(screen.getByTestId('cover-letter-pdf')).toHaveAttribute('href', `${LETTER_URL}/download?format=pdf`)
    expect(screen.getByTestId('cover-letter-stale')).toBeInTheDocument()
  })

  it('shows the error with a Retry button when generation failed', async () => {
    current = { ...letter, status: 'failed', error: 'model fell over' }
    await openDrawer()
    expect(await screen.findByTestId('cover-letter-error')).toHaveTextContent('model fell over')
    await userEvent.click(screen.getByTestId('cover-letter-retry'))
    await waitFor(() => expect(requests).toHaveLength(1))
  })
})
