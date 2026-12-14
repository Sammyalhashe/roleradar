<script lang="ts">
  import type { JobRow, JobStatus } from '../api/types'
  import { WORK_MODE_LABELS } from '../lib/format'
  import ScoreBadge from './ScoreBadge.svelte'

  interface Props {
    job: JobRow
    busy: boolean
    onopen: () => void
    onstatus: (status: JobStatus) => void
  }

  let { job, busy, onopen, onstatus }: Props = $props()

  const excluded = $derived(!job.prefilter_passed && !job.prefilter_override)
  const status = $derived(job.status ?? 'unreviewed')

  function toggle(target: JobStatus) {
    onstatus(status === target ? 'unreviewed' : target)
  }
</script>

<article
  data-testid="job-row"
  data-job-id={job.id}
  class="border-t border-zinc-200 first:border-t-0 dark:border-zinc-800 {excluded || status === 'dismissed' ? 'opacity-50' : ''}"
>
  <button class="block w-full px-3 pb-1 pt-2.5 text-left" onclick={onopen}>
    <span class="flex items-center gap-2">
      <ScoreBadge testId="job-score" score={job.ranking?.fit_score} />
      {#if job.ranking_stale}<span class="text-amber-500" title="Ranking is stale" data-testid="job-stale">●</span>{/if}
      <span class="min-w-0 flex-1 truncate font-mono text-xs" data-testid="job-verdict">{job.ranking?.verdict ?? '—'}</span>
      <span class="chip shrink-0">{status}</span>
      {#if excluded}<span class="chip shrink-0" title={job.prefilter_reason}>filtered</span>{/if}
    </span>
    <span class="mt-1.5 line-clamp-2 block text-sm font-medium" data-testid="job-title">{job.title}</span>
    <span class="mt-0.5 block text-xs text-zinc-500">{job.company_name} · {job.location} · {WORK_MODE_LABELS[job.work_mode]}</span>
    {#if job.salary_text}<span class="mt-0.5 block font-mono text-xs">{job.salary_text}</span>{/if}
  </button>
  <div class="flex gap-2 px-3 pb-2.5 pt-1">
    <button
      class="btn flex-1 font-mono {status === 'saved' ? '!border-sky-500 !bg-sky-500 !text-white' : ''}"
      data-testid="job-card-save"
      aria-pressed={status === 'saved'}
      disabled={busy}
      onclick={() => toggle('saved')}>Save</button
    >
    <button
      class="btn flex-1 font-mono {status === 'dismissed' ? '!border-sky-500 !bg-sky-500 !text-white' : ''}"
      data-testid="job-card-dismiss"
      aria-pressed={status === 'dismissed'}
      disabled={busy}
      onclick={() => toggle('dismissed')}>Dismiss</button
    >
  </div>
</article>
