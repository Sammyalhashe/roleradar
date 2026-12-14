<script lang="ts">
  import { api } from '../api/client'
  import { useLatestSync, useStartSync, useInvalidateAfterSync } from '../lib/queries'
  import { isSyncActive, syncStatusText } from '../lib/syncPolling'

  let { aiConfigured }: { aiConfigured: boolean } = $props()

  const latest = useLatestSync()
  const startSync = useStartSync()
  const invalidateAfterSync = useInvalidateAfterSync()

  const run = $derived(latest.data ?? null)
  const running = $derived(isSyncActive(run))
  const statusText = $derived(syncStatusText(run))
  const lastLogLines = $derived((run?.log ?? []).slice(-6))
  const percent = $derived(
    run && run.progress_total > 0 ? Math.round((run.progress_done / run.progress_total) * 100) : 0,
  )
  let showLog = $state(false)
  let wasRunning = false

  $effect(() => {
    if (wasRunning && !running) void invalidateAfterSync()
    wasRunning = running
  })

  function start() {
    startSync.mutate({ scrape: true, discover: aiConfigured, rank: aiConfigured })
  }

  async function cancel() {
    if (run) await api.cancelSync(run.id)
  }
</script>

<div class="flex items-center gap-2 md:relative">
  <button class="btn-primary font-mono" data-testid="sync-btn" disabled={running || startSync.isPending} onclick={start}>
    {running ? 'Syncing…' : 'Sync & Rank'}
  </button>
  <button
    class="btn flex min-w-28 max-w-56 items-center gap-1 text-left font-mono text-xs max-md:min-w-0"
    data-testid="sync-toggle"
    aria-expanded={showLog}
    title="Show sync log"
    onclick={() => (showLog = !showLog)}
  >
    <span class="flex min-w-0 flex-1 flex-col">
      <span data-testid="sync-status" class="truncate {run?.status === 'failed' ? 'text-red-500' : ''}">
        {statusText}{#if running && run && run.progress_total > 0}&nbsp;{run.progress_done}/{run.progress_total}{/if}
      </span>
      {#if running}
        <span class="mt-0.5 h-1 w-full rounded bg-zinc-300 dark:bg-zinc-700">
          <span class="block h-1 rounded bg-sky-500" style="width: {percent}%"></span>
        </span>
      {/if}
    </span>
    <span aria-hidden="true">▾</span>
  </button>
  {#if running}
    <button class="btn font-mono text-xs" data-testid="sync-cancel" onclick={cancel}>Cancel</button>
  {/if}
  {#if startSync.error}
    <span class="font-mono text-xs text-red-500" role="alert">{startSync.error.message}</span>
  {/if}

  {#if showLog && run}
    <div
      class="absolute top-full z-30 mt-1 rounded max-md:inset-x-2 md:right-0 md:w-96 border border-zinc-300 bg-white p-2 font-mono text-xs shadow-lg dark:border-zinc-700 dark:bg-zinc-900"
    >
      <div class="mb-1 flex items-center justify-between text-zinc-500">
        <span>run #{run.id} · {run.status} · {run.phase}</span>
        {#if running}<button class="btn !py-0" onclick={cancel}>Cancel</button>{/if}
      </div>
      {#each lastLogLines as line, index (index)}
        <div class="truncate" title={line}>{line}</div>
      {:else}
        <div class="text-zinc-500">no log output yet</div>
      {/each}
      {#if run.error}<div class="mt-1 whitespace-pre-wrap text-red-500">{run.error}</div>{/if}
    </div>
  {/if}
</div>
