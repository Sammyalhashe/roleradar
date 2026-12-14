import { describe, expect, it } from 'vitest'
import type { SyncRun } from '../api/types'
import { SYNC_POLL_INTERVAL_MS, isSyncActive, syncRefetchInterval, syncStatusText } from './syncPolling'

const run = (overrides: Partial<SyncRun>): SyncRun => ({
  id: 1,
  status: 'running',
  phase: 'scraping',
  progress_done: 0,
  progress_total: 0,
  stats: {},
  log: [],
  error: null,
  started_at: '2026-01-01T00:00:00Z',
  finished_at: null,
  ...overrides,
})

describe('sync polling', () => {
  it('polls every 1.5s while running', () => {
    expect(syncRefetchInterval(run({ status: 'running' }))).toBe(SYNC_POLL_INTERVAL_MS)
    expect(SYNC_POLL_INTERVAL_MS).toBe(1500)
  })

  it.each(['succeeded', 'failed', 'cancelled'] as const)('stops polling when %s', (status) => {
    expect(syncRefetchInterval(run({ status }))).toBe(false)
    expect(isSyncActive(run({ status }))).toBe(false)
  })

  it('does not poll when there is no run', () => {
    expect(syncRefetchInterval(null)).toBe(false)
    expect(syncRefetchInterval(undefined)).toBe(false)
  })

  it('reports the phase while running and "done" once succeeded', () => {
    expect(syncStatusText(run({ phase: 'ranking' }))).toBe('ranking')
    expect(syncStatusText(run({ status: 'succeeded', phase: 'done' }))).toBe('done')
    expect(syncStatusText(run({ status: 'failed', phase: 'ranking' }))).toBe('failed')
    expect(syncStatusText(null)).toBe('idle')
  })

  it('appends the first line of a failed run error, truncated', () => {
    const failed = (error: string | null) => syncStatusText(run({ status: 'failed', error }))
    expect(failed('Ranking stopped: out of credit\nTraceback...')).toBe('failed: Ranking stopped: out of credit')
    expect(failed('x'.repeat(200))).toBe(`failed: ${'x'.repeat(59)}…`)
    expect(failed('')).toBe('failed')
    expect(syncStatusText(run({ status: 'cancelled', error: 'ignored' }))).toBe('cancelled')
  })
})
