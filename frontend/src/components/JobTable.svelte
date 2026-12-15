<script lang="ts">
  import { untrack } from 'svelte'
  import { createQuery } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import { JOB_RATING_EMOJI } from '../api/types'
  import { WORK_MODE_LABELS } from '../lib/format'
  import { media } from '../lib/media.svelte'
  import { queryKeys, useSetJobStatus } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import { toJobsQuery, type TabFilters } from '../lib/viewState'
  import JobCard from './JobCard.svelte'
  import JobFilters from './JobFilters.svelte'
  import ScoreBadge from './ScoreBadge.svelte'

  const SEARCH_DEBOUNCE_MS = 250
  const CARD_BATCH = 100

  let { resumeId }: { resumeId: number } = $props()

  const filters = $derived(ui.filtersFor(resumeId))
  const jobsQuery = $derived(toJobsQuery(filters))

  const jobs = createQuery(() => ({
    queryKey: queryKeys.jobList(resumeId, jobsQuery),
    queryFn: () => api.jobs(resumeId, jobsQuery),
    placeholderData: (previous) => previous,
  }))
  const companies = createQuery(() => ({ queryKey: queryKeys.companies, queryFn: api.companies }))

  const items = $derived(jobs.data?.items ?? [])
  const categories = $derived([...new Set((companies.data ?? []).map((company) => company.category))].sort())

  const setStatus = useSetJobStatus()

  let searchText = $state(untrack(() => filters.text))
  let focusedIndex = $state(0)
  let cardLimit = $state(CARD_BATCH)

  $effect(() => {
    void jobsQuery
    cardLimit = CARD_BATCH
  })

  function revealMoreCards(sentinel: Element) {
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) cardLimit += CARD_BATCH
      },
      { rootMargin: '600px' },
    )
    observer.observe(sentinel)
    return () => observer.disconnect()
  }

  $effect(() => {
    const text = searchText
    if (text === filters.text) return
    const timer = setTimeout(() => ui.patchFilters(resumeId, { text }), SEARCH_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  })

  function change(patch: Partial<TabFilters>) {
    ui.patchFilters(resumeId, patch)
  }

  function isTypingTarget(target: EventTarget | null): boolean {
    return target instanceof HTMLElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)
  }

  function onKeydown(event: KeyboardEvent) {
    if (ui.openModal || ui.selectedJobId !== null || isTypingTarget(event.target)) return
    if (event.key === 'j') focusedIndex = Math.min(focusedIndex + 1, items.length - 1)
    else if (event.key === 'k') focusedIndex = Math.max(focusedIndex - 1, 0)
    else if (event.key === 'Enter') ui.selectedJobId = items[focusedIndex]?.id ?? null
    else if (event.key === '/') {
      event.preventDefault()
      document.getElementById('job-search')?.focus()
    }
  }

  $effect(() => {
    document.querySelector(`[data-row-index="${focusedIndex}"]`)?.scrollIntoView({ block: 'nearest' })
  })
</script>

<svelte:window onkeydown={onKeydown} />

<JobFilters
  {filters}
  {categories}
  {searchText}
  counts={jobs.data ? { total: jobs.data.total, ranked: jobs.data.ranked, pool: jobs.data.pool } : null}
  onchange={change}
  onsearch={(text) => (searchText = text)}
/>

{#if jobs.isError}
  <p class="font-mono text-red-500" role="alert">Failed to load jobs: {jobs.error.message}</p>
{:else if jobs.isPending}
  <p class="font-mono text-zinc-500">loading jobs…</p>
{:else if items.length === 0}
  <p class="mt-8 text-center font-mono text-zinc-500">No jobs match. Run “Sync &amp; Rank” or loosen the filters.</p>
{:else if media.isPhone}
  <div class="overflow-hidden rounded border border-zinc-200 dark:border-zinc-800">
    {#each items.slice(0, cardLimit) as job (job.id)}
      <JobCard
        {job}
        busy={setStatus.isPending && setStatus.variables?.jobId === job.id}
        onopen={() => (ui.selectedJobId = job.id)}
        onstatus={(status) => setStatus.mutate({ resumeId, jobId: job.id, status })}
      />
    {/each}
    {#if cardLimit < items.length}<div class="h-px" {@attach revealMoreCards}></div>{/if}
  </div>
{:else}
  <div class="overflow-x-auto rounded border border-zinc-200 dark:border-zinc-800">
    <table class="w-full border-collapse text-left text-xs">
      <thead class="bg-zinc-100 font-mono uppercase text-zinc-500 dark:bg-zinc-900">
        <tr>
          <th class="px-2 py-1">Fit</th>
          <th class="px-2 py-1">Verdict</th>
          <th class="px-2 py-1">Title</th>
          <th class="px-2 py-1">Company</th>
          <th class="px-2 py-1">Location</th>
          <th class="px-2 py-1">Mode</th>
          <th class="px-2 py-1">Salary</th>
          <th class="px-2 py-1">Keywords</th>
          <th class="px-2 py-1">Status</th>
        </tr>
      </thead>
      <tbody>
        {#each items as job, index (job.id)}
          {@const excluded = !job.prefilter_passed && !job.prefilter_override}
          <tr
            data-testid="job-row"
            data-job-id={job.id}
            data-row-index={index}
            class="cursor-pointer border-t border-zinc-200 hover:bg-sky-50 dark:border-zinc-800 dark:hover:bg-zinc-900 {index ===
            focusedIndex
              ? 'bg-sky-50 outline outline-1 -outline-offset-1 outline-sky-400 dark:bg-zinc-900'
              : ''} {excluded || job.status === 'dismissed' ? 'opacity-50' : ''}"
            onclick={() => {
              focusedIndex = index
              ui.selectedJobId = job.id
            }}
          >
            <td class="px-2 py-1">
              <ScoreBadge testId="job-score" score={job.ranking?.fit_score} />
              {#if job.ranking_stale}<span class="ml-1 text-amber-500" title="Ranking is stale" data-testid="job-stale">●</span>{/if}
            </td>
            <td class="whitespace-nowrap px-2 py-1" data-testid="job-verdict">{job.ranking?.verdict ?? '—'}</td>
            <td class="max-w-80 truncate px-2 py-1 font-medium" data-testid="job-title" title={job.title}>{job.title}{#if job.feedback}<span class="ml-1" data-testid="job-feedback-marker" title={job.feedback_note ?? 'Your rating'}>{JOB_RATING_EMOJI[job.feedback]}</span>{/if}</td>
            <td class="whitespace-nowrap px-2 py-1">{job.company_name}</td>
            <td class="max-w-40 truncate px-2 py-1 text-zinc-500" title={job.location}>{job.location}</td>
            <td class="whitespace-nowrap px-2 py-1 font-mono">{WORK_MODE_LABELS[job.work_mode]}</td>
            <td class="whitespace-nowrap px-2 py-1 font-mono">{job.salary_text ?? '—'}</td>
            <td class="px-2 py-1">
              {#each job.tech_keywords.slice(0, 4) as keyword (keyword)}<span class="chip mr-0.5">{keyword}</span>{/each}
            </td>
            <td class="whitespace-nowrap px-2 py-1 font-mono">
              {job.status ?? 'unreviewed'}{#if excluded}<span class="chip ml-1" title={job.prefilter_reason}>filtered</span>{/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{/if}
