import type { SyncRun } from '../api/types'

export const SYNC_POLL_INTERVAL_MS = 1500
const MAX_ERROR_CHARS = 60

export function isSyncActive(run: SyncRun | null | undefined): boolean {
  return run?.status === 'running'
}

export function syncRefetchInterval(run: SyncRun | null | undefined): number | false {
  return isSyncActive(run) ? SYNC_POLL_INTERVAL_MS : false
}

export function syncStatusText(run: SyncRun | null | undefined): string {
  if (!run) return 'idle'
  if (run.status === 'running') return run.phase
  if (run.status === 'succeeded') return 'done'
  const firstLine = run.status === 'failed' ? (run.error ?? '').split('\n')[0]!.trim() : ''
  if (!firstLine) return run.status
  const shown = firstLine.length > MAX_ERROR_CHARS ? `${firstLine.slice(0, MAX_ERROR_CHARS - 1)}…` : firstLine
  return `failed: ${shown}`
}
