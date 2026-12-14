import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, buildJobsQuery, type JobsQuery } from './client'

const baseQuery: JobsQuery = {
  sort: 'fit',
  status: [],
  workModes: [],
  categories: [],
  minScore: null,
  text: '',
  includeExcluded: false,
  locationScope: 'any',
  view: 'all',
}

describe('buildJobsQuery', () => {
  it('always sends the sort and omits empty filters', () => {
    expect(buildJobsQuery(baseQuery)).toBe('sort=fit')
  })

  it('repeats array params and maps camelCase to the API names', () => {
    const params = new URLSearchParams(
      buildJobsQuery({
        ...baseQuery,
        sort: 'posted',
        status: ['saved', 'applied'],
        workModes: ['remote'],
        categories: ['infra', 'hft'],
        minScore: 0,
        text: '  kernel ',
        includeExcluded: true,
      }),
    )
    expect(params.get('sort')).toBe('posted')
    expect(params.getAll('status')).toEqual(['saved', 'applied'])
    expect(params.getAll('work_mode')).toEqual(['remote'])
    expect(params.getAll('category')).toEqual(['infra', 'hft'])
    expect(params.get('min_score')).toBe('0')
    expect(params.get('q')).toBe('kernel')
    expect(params.get('include_excluded')).toBe('true')
    expect(params.has('matches_only')).toBe(false)
  })

  it('asks the server for matches only in the matches view', () => {
    expect(new URLSearchParams(buildJobsQuery({ ...baseQuery, view: 'matches' })).get('matches_only')).toBe('true')
  })
})

describe('expired Access session', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('does not follow redirects, so a login bounce is detectable', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    await api.status()
    expect(fetchMock.mock.calls[0]![1]).toMatchObject({ redirect: 'manual' })
  })

  it('reloads the page and rejects with a 401 when the request was redirected to a login', async () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { reload })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ type: 'opaqueredirect', ok: false, status: 0 }))
    await expect(api.status()).rejects.toMatchObject({ name: 'ApiError', status: 401, message: 'Session expired' })
    expect(reload).toHaveBeenCalledOnce()
  })
})

describe('request handling', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('surfaces FastAPI error detail as ApiError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'nope' }), { status: 422 })),
    )
    await expect(api.status()).rejects.toMatchObject({ name: 'ApiError', status: 422, message: 'nope' })
    await expect(api.status()).rejects.toBeInstanceOf(ApiError)
  })

  it('returns undefined for 204 responses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })))
    await expect(api.deleteResume(1)).resolves.toBeUndefined()
  })

  it('uploads resumes as multipart with track_tags as a JSON array string', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 201 }))
    vi.stubGlobal('fetch', fetchMock)
    await api.uploadResume({
      file: new File(['x'], 'cv.md'),
      label: 'Systems',
      trackTags: ['a', 'b'],
      standingContext: 'ctx',
    })
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    const form = init.body as FormData
    expect(url).toBe('/api/resumes')
    expect(form.get('track_tags')).toBe('["a","b"]')
    expect(form.get('label')).toBe('Systems')
    expect(form.get('standing_context')).toBe('ctx')
    expect(form.get('file')).toBeInstanceOf(File)
  })

  it('imports resumes from a URL as JSON and refreshes by id', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('[]', { status: 201 })))
    vi.stubGlobal('fetch', fetchMock)
    await api.importResumeUrl({ url: 'https://cv.example/', label: 'Main', track_tags: ['c++'] })
    await api.refreshResume(7)
    const calls = fetchMock.mock.calls as [string, RequestInit][]
    const [importUrl, importInit] = calls[0]!
    const [refreshUrl, refreshInit] = calls[1]!
    expect(importUrl).toBe('/api/resumes/from-url')
    expect(importInit.method).toBe('POST')
    expect(JSON.parse(importInit.body as string)).toEqual({ url: 'https://cv.example/', label: 'Main', track_tags: ['c++'] })
    expect([refreshUrl, refreshInit.method]).toEqual(['/api/resumes/7/refresh', 'POST'])
  })

  it('reads, starts, force-regenerates and tailors interview prep', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('null', { status: 200 })))
    vi.stubGlobal('fetch', fetchMock)
    await api.prep(2, 9)
    await api.startPrep(2, 9)
    await api.startPrep(2, 9, true)
    await api.buildPrepFocus(2, 9)
    const calls = (fetchMock.mock.calls as [string, RequestInit | undefined][]).map(([url, init]) => [
      init?.method ?? 'GET',
      url,
    ])
    expect(calls).toEqual([
      ['GET', '/api/resumes/2/jobs/9/prep'],
      ['POST', '/api/resumes/2/jobs/9/prep'],
      ['POST', '/api/resumes/2/jobs/9/prep?force=true'],
      ['POST', '/api/resumes/2/jobs/9/prep/focus'],
    ])
  })

  it('reads the push key, subscribes, unsubscribes and sends a test push', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}', { status: 200 })))
    vi.stubGlobal('fetch', fetchMock)
    const subscription = { endpoint: 'https://push.example/1', keys: { p256dh: 'p', auth: 'a' } }
    await api.pushKey()
    await api.subscribePush(subscription)
    await api.unsubscribePush('https://push.example/1')
    await api.testPush()
    const calls = fetchMock.mock.calls as [string, RequestInit][]
    expect(calls.map(([url, init]) => [init.method, url])).toEqual([
      ['GET', '/api/push/key'],
      ['POST', '/api/push/subscriptions'],
      ['DELETE', '/api/push/subscriptions'],
      ['POST', '/api/push/test'],
    ])
    expect(JSON.parse(calls[1]![1].body as string)).toEqual(subscription)
    expect(JSON.parse(calls[2]![1].body as string)).toEqual({ endpoint: 'https://push.example/1' })
  })

  it('sends the sync re-rank body for one resume', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 202 }))
    vi.stubGlobal('fetch', fetchMock)
    await api.startSync({ scrape: false, discover: false, rank: true, resume_ids: [3] })
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(JSON.parse(init.body as string)).toEqual({ scrape: false, discover: false, rank: true, resume_ids: [3] })
  })
})
