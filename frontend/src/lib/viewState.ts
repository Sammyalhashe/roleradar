import type { JobSort, JobStatus, WorkMode } from '../api/types'
import { JOB_STATUSES, WORK_MODES } from '../api/types'
import type { JobsQuery } from '../api/client'
import { LOCATION_SCOPES, type JobView, type LocationScope } from '../api/client'

export interface TabFilters {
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

export const DEFAULT_FILTERS: TabFilters = {
  sort: 'fit',
  status: [],
  workModes: [],
  categories: [],
  minScore: null,
  text: '',
  includeExcluded: false,
  locationScope: 'any',
  view: 'matches',
}

const SORTS: readonly JobSort[] = ['fit', 'comp', 'posted', 'company']
const FILTERS_PREFIX = 'roleradar:filters:'
const ACTIVE_TAB_KEY = 'roleradar:active-tab'

type KeyValueStore = Pick<Storage, 'getItem' | 'setItem'>

function pickAllowed<T extends string>(value: unknown, allowed: readonly T[]): T[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is T => allowed.includes(item as T))
}

function sanitizeFilters(raw: unknown): TabFilters {
  if (typeof raw !== 'object' || raw === null) return { ...DEFAULT_FILTERS }
  const record = raw as Record<string, unknown>
  const sort = SORTS.find((candidate) => candidate === record.sort) ?? DEFAULT_FILTERS.sort
  const minScore = typeof record.minScore === 'number' && Number.isFinite(record.minScore) ? record.minScore : null
  return {
    sort,
    status: pickAllowed(record.status, JOB_STATUSES),
    workModes: pickAllowed(record.workModes, WORK_MODES),
    categories: Array.isArray(record.categories)
      ? record.categories.filter((item): item is string => typeof item === 'string')
      : [],
    minScore,
    text: typeof record.text === 'string' ? record.text : '',
    includeExcluded: record.includeExcluded === true,
    locationScope: LOCATION_SCOPES.find((scope) => scope === record.locationScope) ?? 'any',
    view: record.view === 'all' ? 'all' : 'matches',
  }
}

export function loadTabFilters(store: KeyValueStore, resumeId: number): TabFilters {
  try {
    const stored = store.getItem(FILTERS_PREFIX + resumeId)
    return stored ? sanitizeFilters(JSON.parse(stored)) : { ...DEFAULT_FILTERS }
  } catch {
    return { ...DEFAULT_FILTERS }
  }
}

export function saveTabFilters(store: KeyValueStore, resumeId: number, filters: TabFilters): void {
  store.setItem(FILTERS_PREFIX + resumeId, JSON.stringify(filters))
}

export function loadActiveTab(store: KeyValueStore): number | null {
  const stored = Number(store.getItem(ACTIVE_TAB_KEY))
  return Number.isInteger(stored) && stored > 0 ? stored : null
}

export function saveActiveTab(store: KeyValueStore, resumeId: number): void {
  store.setItem(ACTIVE_TAB_KEY, String(resumeId))
}

export function toJobsQuery(filters: TabFilters): JobsQuery {
  return { ...filters }
}

export function toggleValue<T>(values: readonly T[], value: T): T[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value]
}

export function countActiveFilters(filters: TabFilters): number {
  return [
    filters.status.length > 0,
    filters.workModes.length > 0,
    filters.categories.length > 0,
    filters.minScore !== null,
    filters.includeExcluded,
    filters.locationScope !== DEFAULT_FILTERS.locationScope,
  ].filter(Boolean).length
}

const COUNT_FORMAT = new Intl.NumberFormat('en-US')

export function jobCountLine(view: JobView, counts: { total: number; ranked: number; pool: number }): string {
  const noun = view === 'matches' ? 'matches' : 'jobs'
  const [total, ranked, pool] = [counts.total, counts.ranked, counts.pool].map((n) => COUNT_FORMAT.format(n))
  return `${total} ${noun} · ${ranked} of ${pool} ranked`
}
