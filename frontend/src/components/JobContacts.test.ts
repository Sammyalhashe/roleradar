import { render, screen, waitFor, within } from '@testing-library/svelte'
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

const contact = {
  name: 'Dana Lee',
  title: 'Engineering Manager',
  role: 'hiring_manager',
  email: null,
  profile_url: 'https://www.linkedin.com/in/dana-lee',
  source_url: 'https://acme.example/team',
  confidence: 'high',
  why: 'Leads the trading platform team',
  unverified: false,
  source: 'ai',
}

const found = {
  id: 1,
  job_id: 7,
  status: 'ready',
  error: null,
  provider: 'openai',
  model: 'm',
  contacts: [contact, { ...contact, name: 'Sam Roe', title: 'Recruiter', role: 'recruiter', confidence: 'low', unverified: true }],
  email_pattern: 'first.last@acme.example',
  notes: [],
  updated_at: '2026-01-01T00:00:00Z',
}

const CONTACTS_URL = '/api/jobs/7/contacts'
const MESSAGE_URL = '/api/resumes/1/jobs/7/contacts/message'
let current: unknown
let requests: { method: string; url: string; body: unknown }[]
let writeText: ReturnType<typeof vi.fn>

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split('?')[0]!
      const method = init?.method ?? 'GET'
      if (path === CONTACTS_URL || path === MESSAGE_URL) {
        requests.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined })
      }
      if (path === MESSAGE_URL) return new Response(JSON.stringify({ subject: 'Following up', body: 'Hello Dana' }))
      if (path === CONTACTS_URL && method === 'POST') return new Response(JSON.stringify({ ...found, status: 'pending', contacts: [] }), { status: 202 })
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 0, items: [] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/cover-letter': null,
        '/api/resumes/1/jobs/7/apply-kit': null,
        '/api/resumes/1/jobs/7/prep': null,
        [CONTACTS_URL]: current,
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

async function openDrawer() {
  ui.activeResumeId = 1
  ui.selectedJobId = 7
  render(App)
  return screen.findByTestId('contacts-section')
}

describe('job contacts', () => {
  beforeEach(() => {
    localStorage.clear()
    requests = []
    current = found
    writeText = vi.fn(async () => undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    stubApi()
  })
  afterEach(() => {
    ui.selectedJobId = null
    vi.unstubAllGlobals()
  })

  it('starts a lookup from the find button', async () => {
    current = null
    await openDrawer()
    await userEvent.click(await screen.findByTestId('contacts-start'))
    await waitFor(() => expect(requests).toContainEqual({ method: 'POST', url: CONTACTS_URL, body: undefined }))
    expect(await screen.findByTestId('contacts-pending')).toBeInTheDocument()
  })

  it('lists contacts with badges, an unverified mark and safe links', async () => {
    await openDrawer()
    const [dana, sam] = await screen.findAllByTestId('contact')
    expect(dana).toHaveTextContent('Dana Lee')
    expect(dana).toHaveTextContent('hiring manager')
    expect(dana).toHaveTextContent('high')
    expect(within(dana!).queryByText('unverified')).not.toBeInTheDocument()
    expect(within(sam!).getByText('unverified')).toBeInTheDocument()
    const profile = within(dana!).getByRole('link', { name: /profile/i })
    expect(profile).toHaveAttribute('href', 'https://www.linkedin.com/in/dana-lee')
    expect(profile).toHaveAttribute('target', '_blank')
    expect(profile).toHaveAttribute('rel', 'noreferrer')
    expect(within(dana!).getByRole('link', { name: /source/i })).toHaveAttribute('href', 'https://acme.example/team')
  })

  it('labels the email pattern as a guess', async () => {
    await openDrawer()
    expect(await screen.findByTestId('contacts-email-pattern')).toHaveTextContent(/guess.*first\.last@acme\.example/i)
  })

  it('shows notes and failures', async () => {
    current = { ...found, contacts: [], notes: ['Set a SearXNG URL in settings to search for people'] }
    await openDrawer()
    expect(await screen.findByTestId('contacts-note')).toHaveTextContent('SearXNG')
  })

  it('drafts an editable message and copies it', async () => {
    await openDrawer()
    const [dana] = await screen.findAllByTestId('contact')
    await userEvent.click(within(dana!).getByRole('button', { name: /draft message/i }))
    await waitFor(() => expect(requests).toContainEqual({ method: 'POST', url: MESSAGE_URL, body: { name: 'Dana Lee', title: 'Engineering Manager' } }))

    const box = await within(dana!).findByRole('textbox', { name: /message to/i })
    expect(box).toHaveValue('Hello Dana')
    await userEvent.clear(box)
    await userEvent.type(box, 'Edited')
    await userEvent.click(within(dana!).getByRole('button', { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith('Edited')
  })
})
