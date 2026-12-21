import type {
  ApplicantProfile,
  ApplyKitOut,
  AppStatus,
  CompanyCreate,
  CompanyOut,
  CompanyUpdate,
  ContactMessageOut,
  ConnectionTestResult,
  CoverLetterOut,
  CoverLetterRequest,
  JobCompare,
  JobContactsOut,
  JobDetail,
  JobList,
  JobRating,
  JobSort,
  JobStatus,
  Me,
  PrepOut,
  ProviderCreate,
  ProviderLoginOut,
  ProviderOut,
  ProviderTypeInfo,
  ProviderUpdate,
  NativePushTokenIn,
  PushKeyOut,
  PushSubscriptionIn,
  PushTestOut,
  ResumeDefaults,
  ResumeFromUrl,
  ResumeOut,
  ResumeUpdate,
  StarterWatchlistOut,
  SyncRequest,
  SyncRun,
  SystemSettings,
  UserSettings,
  WorkMode,
} from './types'

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export const LOCATION_SCOPES = ['any', 'nyc_or_remote', 'nyc', 'remote'] as const
export type LocationScope = (typeof LOCATION_SCOPES)[number]

export type JobView = 'matches' | 'all'

export interface JobsQuery {
  sort: JobSort
  status: JobStatus[]
  workModes: WorkMode[]
  categories: string[]
  minScore: number | null
  text: string
  includeExcluded: boolean
  locationScope: LocationScope
  view: JobView
}

export function buildJobsQuery(query: JobsQuery): string {
  const params = new URLSearchParams()
  params.set('sort', query.sort)
  query.status.forEach((value) => params.append('status', value))
  query.workModes.forEach((value) => params.append('work_mode', value))
  query.categories.forEach((value) => params.append('category', value))
  if (query.minScore !== null) params.set('min_score', String(query.minScore))
  const text = query.text.trim()
  if (text) params.set('q', text)
  if (query.includeExcluded) params.set('include_excluded', 'true')
  if (query.locationScope !== 'any') params.set('location_scope', query.locationScope)
  if (query.view === 'matches') params.set('matches_only', 'true')
  return params.toString()
}

async function errorMessage(response: Response): Promise<string> {
  const fallback = `${response.status} ${response.statusText}`.trim()
  try {
    const body: unknown = await response.json()
    if (typeof body === 'object' && body !== null && 'detail' in body) {
      const { detail } = body as { detail: unknown }
      if (typeof detail === 'string') return detail
      if (Array.isArray(detail)) {
        return detail
          .map((item) => (typeof item === 'object' && item && 'msg' in item ? String(item.msg) : String(item)))
          .join('; ')
      }
    }
  } catch {
    // body was not JSON; fall back to the status line
  }
  return fallback
}

interface RequestOptions {
  json?: unknown
  form?: FormData
}

async function request<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
  // The API never redirects, so a redirect means Cloudflare Access is sending an expired session to login.
  const init: RequestInit = { method, redirect: 'manual' }
  if (options.form) {
    init.body = options.form
  } else if (options.json !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(options.json)
  }
  const response = await fetch(path, init)
  if (response.type === 'opaqueredirect') {
    window.location.reload()
    throw new ApiError(401, 'Session expired')
  }
  if (!response.ok) throw new ApiError(response.status, await errorMessage(response))
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export interface ResumeUploadFields {
  file: File
  label: string
  trackTags: string[]
  standingContext: string
}

function resumeUploadForm(fields: ResumeUploadFields): FormData {
  const form = new FormData()
  form.append('file', fields.file)
  form.append('label', fields.label)
  form.append('track_tags', JSON.stringify(fields.trackTags))
  form.append('standing_context', fields.standingContext)
  return form
}

const jobPath = (resumeId: number, jobId: number) => `/api/resumes/${resumeId}/jobs/${jobId}`

export const api = {
  status: () => request<AppStatus>('GET', '/api/status'),

  me: () => request<Me>('GET', '/api/me'),

  settings: () => request<UserSettings>('GET', '/api/settings'),
  saveSettings: (settings: UserSettings) => request<UserSettings>('PUT', '/api/settings', { json: settings }),
  systemSettings: () => request<SystemSettings>('GET', '/api/admin/settings'),
  saveSystemSettings: (settings: SystemSettings) =>
    request<SystemSettings>('PUT', '/api/admin/settings', { json: settings }),

  applicantProfile: () => request<ApplicantProfile>('GET', '/api/applicant-profile'),
  saveApplicantProfile: (profile: ApplicantProfile) =>
    request<ApplicantProfile>('PUT', '/api/applicant-profile', { json: profile }),

  resumeDefaults: () => request<ResumeDefaults>('GET', '/api/resumes/defaults'),
  resumes: () => request<ResumeOut[]>('GET', '/api/resumes'),
  uploadResume: (fields: ResumeUploadFields) =>
    request<ResumeOut>('POST', '/api/resumes', { form: resumeUploadForm(fields) }),
  importResumeUrl: (fields: ResumeFromUrl) =>
    request<ResumeOut[]>('POST', '/api/resumes/from-url', { json: fields }),
  refreshResume: (id: number) => request<ResumeOut>('POST', `/api/resumes/${id}/refresh`),
  refreshPreferences: (id: number) => request<ResumeOut>('POST', `/api/resumes/${id}/preferences/refresh`),
  updateResume: (id: number, patch: ResumeUpdate) =>
    request<ResumeOut>('PATCH', `/api/resumes/${id}`, { json: patch }),
  replaceResumeFile: (id: number, file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<ResumeOut>('PUT', `/api/resumes/${id}/file`, { form })
  },
  uploadCoverLetterSample: (id: number, file: File) => {
    const form = new FormData()
    form.append('file', file)
    return request<ResumeOut>('PUT', `/api/resumes/${id}/cover-letter-sample`, { form })
  },
  clearCoverLetterSample: (id: number) => request<ResumeOut>('DELETE', `/api/resumes/${id}/cover-letter-sample`),
  deleteResume: (id: number) => request<void>('DELETE', `/api/resumes/${id}`),
  reorderResumes: (resumeIds: number[]) =>
    request<ResumeOut[]>('POST', '/api/resumes/reorder', { json: { resume_ids: resumeIds } }),

  jobs: (resumeId: number, query: JobsQuery) =>
    request<JobList>('GET', `/api/resumes/${resumeId}/jobs?${buildJobsQuery(query)}`),
  job: (resumeId: number, jobId: number) => request<JobDetail>('GET', jobPath(resumeId, jobId)),
  setJobStatus: (resumeId: number, jobId: number, status: JobStatus) =>
    request<JobDetail>('PUT', `${jobPath(resumeId, jobId)}/status`, { json: { status } }),
  setJobFeedback: (resumeId: number, jobId: number, rating: JobRating | null, comment: string) =>
    request<JobDetail>('PUT', `${jobPath(resumeId, jobId)}/feedback`, { json: { rating, comment } }),
  rescoreJob: (resumeId: number, jobId: number) =>
    request<JobDetail>('POST', `${jobPath(resumeId, jobId)}/rescore`),
  prep: (resumeId: number, jobId: number) => request<PrepOut | null>('GET', `${jobPath(resumeId, jobId)}/prep`),
  startPrep: (resumeId: number, jobId: number, force = false) =>
    request<PrepOut>('POST', `${jobPath(resumeId, jobId)}/prep${force ? '?force=true' : ''}`),
  buildPrepFocus: (resumeId: number, jobId: number) =>
    request<PrepOut>('POST', `${jobPath(resumeId, jobId)}/prep/focus`),
  jobContacts: (jobId: number) => request<JobContactsOut | null>('GET', `/api/jobs/${jobId}/contacts`),
  findJobContacts: (jobId: number, force = false) =>
    request<JobContactsOut>('POST', `/api/jobs/${jobId}/contacts${force ? '?force=true' : ''}`),
  draftContactMessage: (resumeId: number, jobId: number, name: string, title: string) =>
    request<ContactMessageOut>('POST', `${jobPath(resumeId, jobId)}/contacts/message`, { json: { name, title } }),
  coverLetter: (resumeId: number, jobId: number) =>
    request<CoverLetterOut | null>('GET', `${jobPath(resumeId, jobId)}/cover-letter`),
  writeCoverLetter: (resumeId: number, jobId: number, body: CoverLetterRequest) =>
    request<CoverLetterOut>('POST', `${jobPath(resumeId, jobId)}/cover-letter`, { json: body }),
  saveCoverLetter: (resumeId: number, jobId: number, body: string) =>
    request<CoverLetterOut>('PUT', `${jobPath(resumeId, jobId)}/cover-letter`, { json: { body } }),
  coverLetterDownloadUrl: (resumeId: number, jobId: number, format: 'docx' | 'pdf') =>
    `${jobPath(resumeId, jobId)}/cover-letter/download?format=${format}`,
  prepDownloadUrl: (resumeId: number, jobId: number) => `${jobPath(resumeId, jobId)}/prep/download`,
  applyKit: (resumeId: number, jobId: number) =>
    request<ApplyKitOut | null>('GET', `${jobPath(resumeId, jobId)}/apply-kit`),
  prepareApplyKit: (resumeId: number, jobId: number, force: boolean) =>
    request<ApplyKitOut>('POST', `${jobPath(resumeId, jobId)}/apply-kit`, { json: { force } }),
  saveApplyKit: (resumeId: number, jobId: number, answers: Record<string, string | string[]>) =>
    request<ApplyKitOut>('PUT', `${jobPath(resumeId, jobId)}/apply-kit`, { json: { answers } }),
  compareJob: (jobId: number, a: number, b: number) =>
    request<JobCompare>('GET', `/api/jobs/${jobId}/compare?a=${a}&b=${b}`),
  overridePrefilter: (jobId: number, override: boolean) =>
    request<void>('PUT', `/api/jobs/${jobId}/prefilter-override`, { json: { override } }),

  companies: () => request<CompanyOut[]>('GET', '/api/companies'),
  createCompany: (company: CompanyCreate) => request<CompanyOut>('POST', '/api/companies', { json: company }),
  updateCompany: (id: number, patch: CompanyUpdate) =>
    request<CompanyOut>('PATCH', `/api/companies/${id}`, { json: patch }),
  deleteCompany: (id: number) => request<void>('DELETE', `/api/companies/${id}`),
  addStarterWatchlist: () => request<StarterWatchlistOut>('POST', '/api/companies/starter'),
  verifyCompanies: (ids: number[] | null = null) =>
    request<Record<string, number>>('POST', '/api/companies/verify', { json: ids }),

  providerTypes: () => request<ProviderTypeInfo[]>('GET', '/api/providers/types'),
  providers: () => request<ProviderOut[]>('GET', '/api/providers'),
  createProvider: (provider: ProviderCreate) =>
    request<ProviderOut>('POST', '/api/providers', { json: provider }),
  updateProvider: (id: number, patch: ProviderUpdate) =>
    request<ProviderOut>('PATCH', `/api/providers/${id}`, { json: patch }),
  deleteProvider: (id: number) => request<void>('DELETE', `/api/providers/${id}`),
  activateProvider: (id: number) => request<ProviderOut>('POST', `/api/providers/${id}/activate`),
  testSavedProvider: (id: number) =>
    request<ConnectionTestResult>('POST', `/api/providers/${id}/test`),
  testUnsavedProvider: (provider: ProviderCreate) =>
    request<ConnectionTestResult>('POST', '/api/providers/test', { json: provider }),
  providerLogin: (id: number) => request<ProviderLoginOut>('GET', `/api/providers/${id}/login`),
  startProviderLogin: (id: number) => request<ProviderLoginOut>('POST', `/api/providers/${id}/login`),
  submitProviderLoginCode: (id: number, code: string) =>
    request<ProviderLoginOut>('POST', `/api/providers/${id}/login/code`, { json: { code } }),
  cancelProviderLogin: (id: number) => request<void>('DELETE', `/api/providers/${id}/login`),

  pushKey: () => request<PushKeyOut>('GET', '/api/push/key'),
  subscribePush: (subscription: PushSubscriptionIn) =>
    request<void>('POST', '/api/push/subscriptions', { json: subscription }),
  unsubscribePush: (endpoint: string) =>
    request<void>('DELETE', '/api/push/subscriptions', { json: { endpoint } }),
  registerNativePushToken: (token: string) =>
    request<void>('POST', '/api/push/native-tokens', {
      json: { token, platform: 'android' } satisfies NativePushTokenIn,
    }),
  unregisterNativePushToken: (token: string) =>
    request<void>('DELETE', '/api/push/native-tokens', { json: { token } }),
  testPush: () => request<PushTestOut>('POST', '/api/push/test'),

  startSync: (body: SyncRequest) => request<SyncRun>('POST', '/api/sync', { json: body }),
  latestSync: () => request<SyncRun | null>('GET', '/api/sync/latest'),
  cancelSync: (runId: number) => request<SyncRun>('POST', `/api/sync/${runId}/cancel`),
}
