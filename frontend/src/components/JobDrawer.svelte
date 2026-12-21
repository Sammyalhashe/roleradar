<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import { JOB_RATING_EMOJI, JOB_STATUSES, type JobRating, type ResumeOut } from '../api/types'
  import { WORK_MODE_LABELS, formatDate } from '../lib/format'
  import { queryKeys, useSetJobFeedback, useSetJobStatus } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import ApplyKit from './ApplyKit.svelte'
  import CompareView from './CompareView.svelte'
  import CoverLetter from './CoverLetter.svelte'
  import JobContacts from './JobContacts.svelte'
  import InterviewPrep from './InterviewPrep.svelte'
  import RankingDetail from './RankingDetail.svelte'

  interface Props {
    resumeId: number
    jobId: number
    resumes: ResumeOut[]
    onclose: () => void
  }

  let { resumeId, jobId, resumes, onclose }: Props = $props()

  const client = useQueryClient()
  const job = createQuery(() => ({
    queryKey: queryKeys.job(resumeId, jobId),
    queryFn: () => api.job(resumeId, jobId),
  }))

  function refreshAfterChange() {
    void client.invalidateQueries({ queryKey: queryKeys.jobs(resumeId) })
    void client.invalidateQueries({ queryKey: queryKeys.resumes })
  }

  const setStatus = useSetJobStatus()
  const setFeedback = useSetJobFeedback()
  const rescore = createMutation(() => ({
    mutationFn: () => api.rescoreJob(resumeId, jobId),
    onSuccess: (detail) => {
      client.setQueryData(queryKeys.job(resumeId, jobId), detail)
      refreshAfterChange()
    },
  }))
  const overridePrefilter = createMutation(() => ({
    mutationFn: (override: boolean) => api.overridePrefilter(jobId, override),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.job(resumeId, jobId) })
      refreshAfterChange()
    },
  }))

  const otherResumes = $derived(resumes.filter((resume) => resume.id !== resumeId))
  let compareWith = $state<number | null>(null)
  const detail = $derived(job.data)

  let feedbackDraft = $state<{ rating: JobRating | null; note: string } | null>(null)
  const savedFeedback = $derived({ rating: detail?.feedback ?? null, note: detail?.feedback_note ?? '' })
  const yourTake = $derived(feedbackDraft ?? savedFeedback)
  const feedbackChanged = $derived(
    feedbackDraft !== null && (feedbackDraft.rating !== savedFeedback.rating || feedbackDraft.note !== savedFeedback.note),
  )

  $effect(() => {
    void jobId
    feedbackDraft = null
  })

  function saveFeedback() {
    setFeedback.mutate(
      { resumeId, jobId, rating: yourTake.rating, comment: yourTake.note },
      { onSuccess: () => (feedbackDraft = null) },
    )
  }
</script>

<svelte:window onkeydown={(event) => event.key === 'Escape' && !event.defaultPrevented && onclose()} />

<aside
  data-testid="job-drawer"
  aria-label="Job details"
  class="pt-safe pb-safe fixed inset-y-0 right-0 z-30 flex w-full flex-col border-l border-zinc-300 bg-white shadow-2xl dark:border-zinc-700 dark:bg-zinc-900 {compareWith !== null
    ? 'max-w-5xl'
    : 'max-w-2xl'}"
>
  <header class="flex items-start justify-between gap-2 border-b border-zinc-200 px-4 py-2 dark:border-zinc-800">
    <div class="min-w-0">
      <h2 class="text-base font-semibold md:truncate">{detail?.title ?? 'Loading…'}</h2>
      {#if detail}
        <p class="font-mono text-xs text-zinc-500">
          {detail.company_name} · {detail.location} · {WORK_MODE_LABELS[detail.work_mode]} · {detail.salary_text ?? 'no salary'} ·
          posted {formatDate(detail.posted_at)}
        </p>
      {/if}
    </div>
    <div class="flex shrink-0 items-center gap-2">
      {#if detail}
        <a
          class="btn-primary"
          data-testid="job-apply-link"
          href={detail.canonical_url}
          target="_blank"
          rel="noopener noreferrer">Apply ↗</a
        >
      {/if}
      <button class="btn" data-testid="job-drawer-close" aria-label="Close drawer" onclick={onclose}>✕</button>
    </div>
  </header>

  <div class="flex-1 space-y-4 overflow-y-auto p-4">
    {#if job.isError}
      <p class="text-red-500" role="alert">Failed to load job: {job.error.message}</p>
    {:else if !detail}
      <p class="font-mono text-zinc-500">loading…</p>
    {:else}
      <div class="flex flex-wrap items-center gap-2">
        {#each JOB_STATUSES as status (status)}
          <button
            class="btn font-mono {(detail.status ?? 'unreviewed') === status ? '!border-sky-500 !bg-sky-500 !text-white' : ''}"
            data-testid="job-status-{status}"
            aria-pressed={(detail.status ?? 'unreviewed') === status}
            disabled={setStatus.isPending}
            onclick={() => setStatus.mutate({ resumeId, jobId, status })}>{status}</button
          >
        {/each}
        <button class="btn ml-auto font-mono" data-testid="job-rescore-btn" disabled={rescore.isPending} onclick={() => rescore.mutate()}>
          {rescore.isPending ? 'Re-scoring…' : 'Re-score'}
        </button>
      </div>
      {#each [setStatus.error, setFeedback.error, rescore.error, overridePrefilter.error] as error, index (index)}
        {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
      {/each}

      <section data-testid="job-feedback" class="space-y-2 rounded border border-zinc-200 p-2 dark:border-zinc-800">
        <div class="flex items-center justify-between">
          <h3 class="label">Your take</h3>
          <button class="text-xs text-sky-600 hover:underline dark:text-sky-400" data-testid="job-feedback-learned-link" onclick={() => ui.show('resume-edit')}>
            See what it has learned →
          </button>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          {#each ['up', 'down'] as const as rating (rating)}
            <button
              class="btn {yourTake.rating === rating ? '!border-sky-500 !bg-sky-500 !text-white' : ''}"
              data-testid="job-feedback-{rating}"
              aria-label={rating === 'up' ? 'Good fit' : 'Poor fit'}
              aria-pressed={yourTake.rating === rating}
              onclick={() => (feedbackDraft = { ...yourTake, rating: yourTake.rating === rating ? null : rating })}
              >{JOB_RATING_EMOJI[rating]}</button
            >
          {/each}
        </div>
        <textarea
          class="input h-16 text-xs"
          data-testid="job-feedback-note"
          aria-label="Why (optional)"
          placeholder="Why? (optional)"
          maxlength="500"
          disabled={yourTake.rating === null}
          value={yourTake.note}
          oninput={(event) => (feedbackDraft = { ...yourTake, note: event.currentTarget.value })}
        ></textarea>
        <button class="btn-primary" data-testid="job-feedback-save" disabled={!feedbackChanged || setFeedback.isPending} onclick={saveFeedback}>
          Save
        </button>
      </section>

      {#if !detail.prefilter_passed || detail.prefilter_override}
        <label class="flex items-center gap-2 rounded border border-amber-400 bg-amber-50 p-2 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100">
          <input
            type="checkbox"
            data-testid="job-prefilter-override"
            checked={detail.prefilter_override}
            disabled={overridePrefilter.isPending}
            onchange={(event) => overridePrefilter.mutate(event.currentTarget.checked)}
          />
          Excluded by prefilter{detail.prefilter_reason ? `: ${detail.prefilter_reason}` : ''}. Include it anyway.
        </label>
      {/if}

      {#if detail.ranking_stale}
        <p class="text-xs text-amber-500">This ranking predates the latest resume edit. Re-score to refresh it.</p>
      {/if}

      <RankingDetail ranking={detail.ranking ?? null} />

      <InterviewPrep {resumeId} {jobId} />

      <JobContacts {resumeId} {jobId} />

      <ApplyKit {resumeId} {jobId} applied={detail.status === 'applied'} />

      <CoverLetter {resumeId} {jobId} hasSample={resumes.find((r) => r.id === resumeId)?.has_cover_letter_sample ?? false} />

      {#if otherResumes.length > 0}
        <div class="flex items-center gap-2 font-mono text-xs">
          <label for="compare-with">Compare with…</label>
          <select
            id="compare-with"
            class="input !w-auto"
            value={compareWith ?? ''}
            onchange={(event) => (compareWith = event.currentTarget.value ? Number(event.currentTarget.value) : null)}
          >
            <option value="">—</option>
            {#each otherResumes as resume (resume.id)}
              <option value={resume.id}>{resume.label}</option>
            {/each}
          </select>
        </div>
        {#if compareWith !== null}
          <CompareView {jobId} a={resumeId} b={compareWith} />
        {/if}
      {/if}

      <section>
        <h3 class="label">Description</h3>
        <div class="whitespace-pre-wrap text-sm leading-relaxed">{detail.description}</div>
      </section>
    {/if}
  </div>
</aside>
