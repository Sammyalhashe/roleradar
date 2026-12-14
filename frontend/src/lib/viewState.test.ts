import { beforeEach, describe, expect, it } from 'vitest'
import {
  DEFAULT_FILTERS,
  countActiveFilters,
  jobCountLine,
  loadActiveTab,
  loadTabFilters,
  saveActiveTab,
  saveTabFilters,
  toggleValue,
  type TabFilters,
} from './viewState'

function memoryStore() {
  const data = new Map<string, string>()
  return {
    data,
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
  }
}

describe('view state persistence', () => {
  let store: ReturnType<typeof memoryStore>
  beforeEach(() => {
    store = memoryStore()
  })

  it('returns defaults for a tab with no saved state', () => {
    expect(loadTabFilters(store, 7)).toEqual(DEFAULT_FILTERS)
  })

  it('round-trips filters independently per tab', () => {
    const filters: TabFilters = {
      sort: 'comp',
      status: ['saved'],
      workModes: ['remote', 'hybrid'],
      categories: ['infra'],
      minScore: 70,
      text: 'rust',
      includeExcluded: true,
      locationScope: 'remote',
      view: 'all',
    }
    saveTabFilters(store, 1, filters)
    expect(loadTabFilters(store, 1)).toEqual(filters)
    expect(loadTabFilters(store, 2)).toEqual(DEFAULT_FILTERS)
  })

  it('discards corrupt or hostile stored values', () => {
    store.setItem('roleradar:filters:1', '{not json')
    expect(loadTabFilters(store, 1)).toEqual(DEFAULT_FILTERS)

    store.setItem(
      'roleradar:filters:2',
      JSON.stringify({ sort: 'bogus', status: ['saved', 'nope'], workModes: 'remote', minScore: 'x', text: 5 }),
    )
    expect(loadTabFilters(store, 2)).toEqual({ ...DEFAULT_FILTERS, status: ['saved'] })
  })

  it('opens tabs with filters saved before the view toggle existed on matches', () => {
    expect(DEFAULT_FILTERS.view).toBe('matches')
    store.setItem('roleradar:filters:3', JSON.stringify({ sort: 'comp', status: ['saved'] }))
    expect(loadTabFilters(store, 3)).toMatchObject({ sort: 'comp', view: 'matches' })
    store.setItem('roleradar:filters:4', JSON.stringify({ view: 'bogus' }))
    expect(loadTabFilters(store, 4).view).toBe('matches')
    store.setItem('roleradar:filters:5', JSON.stringify({ view: 'all' }))
    expect(loadTabFilters(store, 5).view).toBe('all')
  })

  it('persists the active tab and rejects invalid ids', () => {
    expect(loadActiveTab(store)).toBeNull()
    saveActiveTab(store, 4)
    expect(loadActiveTab(store)).toBe(4)
    store.setItem('roleradar:active-tab', 'abc')
    expect(loadActiveTab(store)).toBeNull()
  })

  it('toggles values in and out of a list', () => {
    expect(toggleValue(['a'], 'b')).toEqual(['a', 'b'])
    expect(toggleValue(['a', 'b'], 'a')).toEqual(['b'])
  })
})

describe('active filter count', () => {
  it('is zero for defaults, ignoring search text and sort', () => {
    expect(countActiveFilters(DEFAULT_FILTERS)).toBe(0)
    expect(countActiveFilters({ ...DEFAULT_FILTERS, text: 'rust', sort: 'comp', view: 'all' })).toBe(0)
  })

  it('counts each non-default group once regardless of how many values it holds', () => {
    expect(
      countActiveFilters({
        ...DEFAULT_FILTERS,
        status: ['saved', 'applied'],
        workModes: ['remote', 'hybrid'],
        categories: ['infra'],
        minScore: 0,
        includeExcluded: true,
        locationScope: 'remote',
      }),
    ).toBe(6)
  })
})

describe('job count line', () => {
  it('reports matches against how much of the pool is ranked', () => {
    expect(jobCountLine('matches', { total: 24, ranked: 186, pool: 3180 })).toBe('24 matches · 186 of 3,180 ranked')
  })

  it('reports plain jobs in the all view', () => {
    expect(jobCountLine('all', { total: 3180, ranked: 186, pool: 3180 })).toBe('3,180 jobs · 186 of 3,180 ranked')
  })
})
