import type { SyncRun } from '../api/types'

export const SYNC_POLL_INTERVAL_MS = 1500

export function isSyncActive(run: SyncRun | null | undefined): boolean {
  return run?.status === 'running'
}

export function syncRefetchInterval(run: SyncRun | null | undefined): number | false {
  return isSyncActive(run) ? SYNC_POLL_INTERVAL_MS : false
}

export function syncStatusText(run: SyncRun | null | undefined): string {
  if (!run) return 'idle'
  if (run.status === 'running') return run.phase
  return run.status === 'succeeded' ? 'done' : run.status
}
