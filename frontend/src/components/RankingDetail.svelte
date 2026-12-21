<script lang="ts">
  import type { RankingOut } from '../api/types'
  import ScoreBadge from './ScoreBadge.svelte'

  interface Props {
    ranking: RankingOut | null
    testIds?: boolean
  }

  let { ranking, testIds = true }: Props = $props()

  const testId = (name: string) => (testIds ? name : undefined)

  const REVIEW_SCORE_DELTA = 5
  const reviewNote = $derived.by(() => {
    const first = ranking?.first_pass
    if (!ranking?.reviewed_model || !first) return null
    const moved = first.verdict !== ranking.verdict || Math.abs(first.fit_score - ranking.fit_score) >= REVIEW_SCORE_DELTA
    return moved ? `Reviewed by ${ranking.reviewed_model} · first pass ${first.fit_score} ${first.verdict}` : null
  })
</script>

{#if !ranking}
  <p class="rounded border border-dashed border-zinc-300 p-3 text-xs text-zinc-500 dark:border-zinc-700">
    Not ranked against this resume yet.
  </p>
{:else}
  <section class="space-y-3">
    <div class="flex items-center gap-2 max-md:flex-wrap">
      <ScoreBadge score={ranking.fit_score} />
      <span class="font-semibold">{ranking.verdict}</span>
      <span class="ml-auto font-mono text-[11px] text-zinc-500">{ranking.provider} · {ranking.model}</span>
    </div>
    {#if reviewNote}
      <p data-testid={testId('job-review-note')} class="text-xs text-zinc-500">{reviewNote}</p>
    {/if}

    <div>
      <h3 class="label">Why it fits this resume</h3>
      <p data-testid={testId('job-why-fits')}>{ranking.why_it_fits_this_resume}</p>
    </div>

    <div>
      <h3 class="label">Comp reality check</h3>
      <p data-testid={testId('job-comp-check')}>{ranking.comp_reality_check}</p>
    </div>

    <div>
      <h3 class="label">Buzzword decode</h3>
      <dl data-testid={testId('job-buzzwords')} class="space-y-1">
        {#each ranking.buzzword_decode as entry, index (index)}
          <div class="flex flex-col md:flex-row md:gap-2">
            <dt class="font-mono font-semibold">{entry.phrase}</dt>
            <dd class="text-zinc-600 dark:text-zinc-400">→ {entry.meaning}</dd>
          </div>
        {:else}
          <p class="text-zinc-500">none</p>
        {/each}
      </dl>
    </div>

    <div>
      <h3 class="label">Missing / watch-outs</h3>
      <ul class="list-inside list-disc">
        {#each ranking.missing_or_watchouts as item, index (index)}<li>{item}</li>{:else}<li class="list-none text-zinc-500">none</li>{/each}
      </ul>
    </div>
  </section>
{/if}
