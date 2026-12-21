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

const ranking = {
  id: 1,
  resume_id: 1,
  job_id: 7,
  provider: 'anthropic',
  model: 'haiku',
  fit_score: 84,
  verdict: 'Worth Applying',
  comp_reality_check: 'ok',
  comp_viability: 0.9,
  why_it_fits_this_resume: 'fits',
  buzzword_decode: [],
  missing_or_watchouts: [],
  created_at: '',
  reviewed_model: 'claude-sonnet-5-5',
  first_pass: { fit_score: 84, verdict: 'Worth Applying' },
}

let job: Record<string, unknown>

function jobWith(rankingFields: Record<string, unknown>) {
  return {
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
    description: '',
    feedback: null,
    feedback_note: null,
    ranking: { ...ranking, ...rankingFields },
  }
}

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = url.split('?')[0]!
      const routes: Record<string, unknown> = {
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 1, job_count: 1, company_count: 0, current_sync: null },
        '/api/resumes': [resume],
        '/api/sync/latest': null,
        '/api/companies': [],
        '/api/resumes/1/jobs': { resume_id: 1, total: 1, ranked: 1, pool: 1, items: [job] },
        '/api/resumes/1/jobs/7': job,
        '/api/resumes/1/jobs/7/prep': null,
        '/api/resumes/1/jobs/7/cover-letter': null,
        '/api/resumes/1/jobs/7/apply-kit': null,
      }
      return path in routes ? new Response(JSON.stringify(routes[path])) : new Response('{}', { status: 404 })
    }),
  )
})
afterEach(() => {
  ui.selectedJobId = null
  ui.closeModal()
  vi.unstubAllGlobals()
})

async function openDrawer() {
  ui.activeResumeId = 1
  ui.selectedJobId = 7
  render(App)
  await screen.findByTestId('job-feedback')
}

describe('review line in the job drawer', () => {
  it('shows who reviewed it and the first pass when the verdict changed', async () => {
    job = jobWith({ fit_score: 52, verdict: 'Stretch / Pivot' })
    await openDrawer()

    expect(await screen.findByTestId('job-review-note')).toHaveTextContent(
      'Reviewed by claude-sonnet-5-5 · first pass 84 Worth Applying',
    )
  })

  it('shows it when the score moved by 5 or more with the same verdict', async () => {
    job = jobWith({ fit_score: 79 })
    await openDrawer()

    expect(await screen.findByTestId('job-review-note')).toBeInTheDocument()
  })

  it('stays quiet when the review barely changed anything', async () => {
    job = jobWith({ fit_score: 81 })
    await openDrawer()
    await screen.findByTestId('job-why-fits')

    expect(screen.queryByTestId('job-review-note')).not.toBeInTheDocument()
  })

  it('stays quiet for rankings that were never reviewed', async () => {
    job = jobWith({ reviewed_model: null, first_pass: null, fit_score: 40, verdict: 'Skip' })
    await openDrawer()
    await screen.findByTestId('job-why-fits')

    expect(screen.queryByTestId('job-review-note')).not.toBeInTheDocument()
  })
})
