import { render, screen } from '@testing-library/svelte'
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

const pack = {
  id: 1,
  job_id: 7,
  status: 'ready',
  error: null,
  provider: 'openai',
  model: 'm',
  leetcode: [],
  concepts: [],
  questions: [],
  notes: [],
  stale: false,
  focus: null,
  focus_stale: false,
  leetcode_credits: {},
  updated_at: '2026-01-01T00:00:00Z',
}

const PREP_URL = '/api/resumes/1/jobs/7/prep'
let current: unknown

function stubApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 0, items: [] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/cover-letter': null,
        '/api/resumes/1/jobs/7/apply-kit': null,
        [PREP_URL]: current,
      }
      const path = url.split('?')[0]!
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
}

async function openDrawer() {
  ui.activeResumeId = 1
  ui.selectedJobId = 7
  render(App)
  return screen.findByTestId('prep-section')
}

describe('interview prep download', () => {
  beforeEach(() => {
    localStorage.clear()
    stubApi()
  })
  afterEach(() => {
    ui.selectedJobId = null
    vi.unstubAllGlobals()
  })

  it('links to the PDF once the pack is ready', async () => {
    current = pack
    await openDrawer()
    const link = await screen.findByTestId('prep-download')
    expect(link).toHaveAttribute('href', `${PREP_URL}/download`)
    expect(link).toHaveAttribute('download')
  })

  it.each([
    ['pending', { ...pack, status: 'pending' }],
    ['failed', { ...pack, status: 'failed', error: 'boom' }],
    ['missing', null],
  ])('hides the link while the pack is %s', async (_name, value) => {
    current = value
    const section = await openDrawer()
    await vi.waitFor(() => expect(section).not.toHaveTextContent('Loading'))
    expect(screen.queryByTestId('prep-download')).not.toBeInTheDocument()
  })
})
