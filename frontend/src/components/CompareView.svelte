<script lang="ts">
  import { createQuery } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import { queryKeys } from '../lib/queries'
  import RankingDetail from './RankingDetail.svelte'

  let { jobId, a, b }: { jobId: number; a: number; b: number } = $props()

  const comparison = createQuery(() => ({
    queryKey: queryKeys.compare(jobId, a, b),
    queryFn: () => api.compareJob(jobId, a, b),
  }))
</script>

{#if comparison.isError}
  <p class="text-red-500" role="alert">Compare failed: {comparison.error.message}</p>
{:else if comparison.data}
  <div class="grid grid-cols-1 gap-4 md:grid-cols-2 border-t border-zinc-200 pt-3 dark:border-zinc-800" data-testid="compare-view">
    {#each [comparison.data.a, comparison.data.b] as side (side.resume_id)}
      <div class="min-w-0">
        <h3 class="mb-2 font-mono text-sm font-bold text-sky-500">{side.label}</h3>
        <RankingDetail ranking={side.ranking} testIds={false} />
      </div>
    {/each}
  </div>
{:else}
  <p class="font-mono text-zinc-500">loading comparison…</p>
{/if}
