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

const YES_NO = [
  { value: '1', label: 'Yes' },
  { value: '0', label: 'No' },
]

const kit = {
  id: 1,
  job_id: 7,
  resume_id: 1,
  status: 'ready',
  error: null,
  ats: 'greenhouse',
  apply_url: 'https://boards.greenhouse.io/acme/jobs/7',
  coverage_note: 'This site may ask extra questions not shown here.',
  questions: [
    { key: 'first_name', label: 'First Name', required: true, kind: 'text', options: [], group: 'standard' },
    { key: 'resume', label: 'Resume/CV', required: true, kind: 'file', options: [], group: 'standard' },
    { key: 'why', label: 'Why us?', required: true, kind: 'textarea', options: [], group: 'custom' },
    { key: 'auth', label: 'Authorized?', required: true, kind: 'select', options: YES_NO, group: 'custom' },
    {
      key: 'langs',
      label: 'Languages',
      required: false,
      kind: 'multiselect',
      options: [
        { value: 'a', label: 'C++' },
        { value: 'b', label: 'Rust' },
      ],
      group: 'custom',
    },
    { key: 'ack', label: 'I acknowledge the arbitration agreement', required: true, kind: 'multiselect', options: [{ value: 'ack', label: 'I acknowledge' }], group: 'custom' },
    { key: 'gender', label: 'Gender', required: false, kind: 'select', options: [{ value: '1', label: 'Male' }], group: 'demographic' },
  ],
  answers: {
    first_name: { value: 'Alex', confidence: 'high', note: '', edited: false },
    resume: { value: '', confidence: 'high', note: '', edited: false },
    why: { value: 'I love gateways.', confidence: 'low', note: 'Guessed from the resume', edited: false },
    auth: { value: '1', confidence: 'high', note: '', edited: false },
    langs: { value: ['a', 'b'], confidence: 'high', note: '', edited: false },
    ack: { value: [], confidence: 'low', note: 'Read and tick this yourself', edited: false, needs_you: true },
    gender: { value: '', confidence: 'low', note: 'Add this to your applicant profile', edited: false },
  },
  files: { resume: '/api/resumes/1/file' },
  provider: 'openai',
  model: 'm',
  stale: false,
  updated_at: '2026-01-01T00:00:00Z',
}

const KIT_URL = '/api/resumes/1/jobs/7/apply-kit'
let current: unknown
let requests: { method: string; url: string; body: unknown }[]
let writeText: ReturnType<typeof vi.fn>

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split('?')[0]!
      const method = init?.method ?? 'GET'
      if (method !== 'GET' && (path === KIT_URL || path.endsWith('/status'))) {
        requests.push({ method, url: path, body: JSON.parse(String(init?.body ?? 'null')) })
        if (path.endsWith('/status')) return new Response(JSON.stringify({ ...job, status: 'applied' }))
        return new Response(JSON.stringify(kit))
      }
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 0, items: [] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/prep': null,
        '/api/resumes/1/jobs/7/cover-letter': null,
        [KIT_URL]: current,
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

async function openDrawer() {
  ui.activeResumeId = 1
  ui.selectedJobId = 7
  render(App)
  return screen.findByTestId('apply-kit-section')
}

describe('apply kit', () => {
  beforeEach(() => {
    localStorage.clear()
    current = kit
    requests = []
    writeText = vi.fn(async () => undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    stubApi()
  })
  afterEach(() => {
    ui.selectedJobId = null
    vi.unstubAllGlobals()
  })

  it('offers to prepare a kit when none exists', async () => {
    current = null
    await openDrawer()
    await userEvent.click(await screen.findByTestId('apply-kit-start'))
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'POST', url: KIT_URL })
  })

  it('renders each question by kind with its drafted answer and the coverage note', async () => {
    await openDrawer()
    expect(await screen.findByTestId('apply-kit-note')).toHaveTextContent(/extra questions/)
    expect(screen.getByTestId('apply-kit-answer-first_name')).toHaveValue('Alex')
    expect(screen.getByTestId('apply-kit-answer-why').tagName).toBe('TEXTAREA')
    expect(screen.getByTestId('apply-kit-answer-auth')).toHaveValue('1')
    expect(screen.getByTestId('apply-kit-answer-langs')).toHaveValue(['a', 'b'])
    expect(screen.getByTestId('apply-kit-file-resume')).toHaveAttribute('href', '/api/resumes/1/file')
  })

  it('highlights low-confidence answers with the AI note and marks blanks to fill', async () => {
    await openDrawer()
    expect(await screen.findByTestId('apply-kit-low-why')).toHaveTextContent('Guessed from the resume')
    expect(screen.getByTestId('apply-kit-low-gender')).toHaveTextContent('Add this to your applicant profile')
    expect(screen.queryByTestId('apply-kit-low-first_name')).not.toBeInTheDocument()
    expect(screen.queryByTestId('apply-kit-low-auth')).not.toBeInTheDocument()
  })

  it('shows acknowledgements as needing you, distinct from low-confidence answers', async () => {
    await openDrawer()
    expect(await screen.findByTestId('apply-kit-needs-you-ack')).toHaveTextContent('Read and tick this yourself')
    expect(screen.queryByTestId('apply-kit-low-ack')).not.toBeInTheDocument()
    expect(screen.queryByTestId('apply-kit-needs-you-why')).not.toBeInTheDocument()
    await userEvent.selectOptions(screen.getByTestId('apply-kit-answer-ack'), 'ack')
    expect(screen.queryByTestId('apply-kit-needs-you-ack')).not.toBeInTheDocument()
  })

  it('copies all answers as "label: answer" lines, skipping blanks and files', async () => {
    await openDrawer()
    await userEvent.click(await screen.findByTestId('apply-kit-copy-all'))
    expect(writeText).toHaveBeenCalledWith(
      'First Name: Alex\nWhy us?: I love gateways.\nAuthorized?: Yes\nLanguages: C++, Rust',
    )
  })

  it('copies a single answer', async () => {
    await openDrawer()
    await userEvent.click(await screen.findByTestId('apply-kit-copy-auth'))
    expect(writeText).toHaveBeenCalledWith('Yes')
  })

  it('keeps Save disabled until an answer changes, then sends only the changes', async () => {
    await openDrawer()
    const save = await screen.findByTestId('apply-kit-save')
    expect(save).toBeDisabled()
    await userEvent.type(screen.getByTestId('apply-kit-answer-why'), ' Truly.')
    expect(save).toBeEnabled()
    await userEvent.click(save)
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'PUT', body: { answers: { why: 'I love gateways. Truly.' } } })
  })

  it('links to the application and marks the job applied through the status mutation', async () => {
    await openDrawer()
    const open = await screen.findByTestId('apply-kit-open')
    expect(open).toHaveAttribute('href', kit.apply_url)
    expect(open).toHaveAttribute('target', '_blank')
    await userEvent.click(screen.getByTestId('apply-kit-mark-applied'))
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'PUT', url: '/api/resumes/1/jobs/7/status', body: { status: 'applied' } })
  })

  it('warns when the kit is stale and regenerates without forcing', async () => {
    current = { ...kit, stale: true }
    await openDrawer()
    expect(await screen.findByTestId('apply-kit-stale')).toBeInTheDocument()
    await userEvent.click(screen.getByTestId('apply-kit-regenerate'))
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ method: 'POST', body: { force: false } })
  })

  it('shows the error with a Retry button when preparation failed', async () => {
    current = { ...kit, status: 'failed', error: 'model fell over' }
    await openDrawer()
    expect(await screen.findByTestId('apply-kit-error')).toHaveTextContent('model fell over')
    await userEvent.click(screen.getByTestId('apply-kit-retry'))
    await waitFor(() => expect(requests).toHaveLength(1))
  })
})
