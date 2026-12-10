import { render, screen, waitFor } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App.svelte'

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
  created_at: '',
  updated_at: '',
}

const job = {
  id: 10,
  company_id: 1,
  company_name: 'Acme',
  company_category: 'infra',
  source: 'greenhouse',
  canonical_url: 'https://example.com/job',
  title: 'Staff Systems Engineer',
  location: 'New York',
  work_mode: 'onsite',
  salary_text: '$300k',
  salary_min: 300000,
  salary_max: 300000,
  tech_keywords: ['rust'],
  posted_at: null,
  prefilter_passed: true,
  prefilter_reason: null,
  prefilter_override: false,
  first_seen_at: '',
  status: 'unreviewed',
  ranking_stale: false,
  ranking: {
    id: 1,
    resume_id: 1,
    job_id: 10,
    provider: 'p',
    model: 'm',
    fit_score: 91,
    verdict: 'Strong Target',
    comp_reality_check: 'fine',
    comp_viability: 1,
    why_it_fits_this_resume: 'because',
    buzzword_decode: [{ phrase: 'rockstar', meaning: 'overwork' }],
    missing_or_watchouts: [],
    created_at: '',
  },
}

const routes: Record<string, unknown> = {
  '/api/status': { ai_configured: false, active_provider: null, resume_count: 1, job_count: 1, company_count: 1, current_sync: null },
  '/api/resumes': [resume],
  '/api/sync/latest': null,
  '/api/companies': [],
  '/api/resumes/1/jobs': { resume_id: 1, total: 1, items: [job] },
  '/api/resumes/1/jobs/10': { ...job, description: 'desc' },
}

describe('App', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const body = routes[url.split('?')[0]!]
        return body === undefined ? new Response('{}', { status: 404 }) : new Response(JSON.stringify(body))
      }),
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('shows onboarding, the resume tab, and job rows; opens the drawer', async () => {
    render(App)
    expect(await screen.findByTestId('ai-onboarding')).toBeInTheDocument()
    const tab = await screen.findByTestId('resume-tab')
    await waitFor(() => expect(tab).toHaveAttribute('aria-selected', 'true'))
    const row = await screen.findByTestId('job-row')
    expect(row).toHaveAttribute('data-job-id', '10')
    expect(screen.getByTestId('job-score')).toHaveTextContent('91')
    expect(screen.getByTestId('job-verdict')).toHaveTextContent('Strong Target')

    await userEvent.click(row)
    expect(await screen.findByTestId('job-why-fits')).toHaveTextContent('because')
    expect(screen.getByTestId('job-apply-link')).toHaveAttribute('target', '_blank')
    expect(screen.getByTestId('job-buzzwords')).toHaveTextContent('rockstar')
    expect(screen.getByTestId('sync-status')).toHaveTextContent('idle')
  })
})
