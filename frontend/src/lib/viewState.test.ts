import { beforeEach, describe, expect, it } from 'vitest'
import {
  DEFAULT_FILTERS,
  countActiveFilters,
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
    expect(countActiveFilters({ ...DEFAULT_FILTERS, text: 'rust', sort: 'comp' })).toBe(0)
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
