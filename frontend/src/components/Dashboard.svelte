<script lang="ts">
  import { media } from '../lib/media.svelte'
  import { useResumes, useStartSync, useStatus } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import JobDrawer from './JobDrawer.svelte'
  import JobTable from './JobTable.svelte'
  import OnboardingBanner from './OnboardingBanner.svelte'
  import ProviderSettings from './ProviderSettings.svelte'
  import ResumeEdit from './ResumeEdit.svelte'
  import ResumeUpload from './ResumeUpload.svelte'
  import TopBar from './TopBar.svelte'
  import Watchlist from './Watchlist.svelte'

  const status = useStatus()
  const resumesQuery = useResumes()
  const startSync = useStartSync()

  const resumes = $derived(resumesQuery.data ?? [])
  const activeResume = $derived(resumes.find((resume) => resume.id === ui.activeResumeId))
  const staleCount = $derived(activeResume?.stale_ranking_count ?? 0)

  $effect(() => {
    const first = resumes[0]
    if (first && !activeResume) ui.selectTab(first.id)
  })

  $effect(() => {
    if (!media.isPhone || (ui.selectedJobId === null && ui.openModal === null)) return
    document.documentElement.style.overflow = 'hidden'
    return () => (document.documentElement.style.overflow = '')
  })

  function rerank(resumeId: number) {
    startSync.mutate({ scrape: false, discover: false, rank: true, resume_ids: [resumeId] })
  }
</script>

<TopBar {resumes} aiConfigured={status.data?.ai_configured ?? false} />

{#if status.data && !status.data.ai_configured}
  <OnboardingBanner />
{/if}

<main class="px-3 py-3">
  {#if resumesQuery.isPending}
    <p class="font-mono text-zinc-500">loading…</p>
  {:else if resumesQuery.isError}
    <p class="font-mono text-red-500" role="alert">Failed to load resumes: {resumesQuery.error.message}</p>
  {:else if !activeResume}
    <div class="mx-auto mt-16 max-w-md text-center">
      <p class="mb-3 font-mono text-zinc-500">No resumes yet. Upload one to start ranking jobs against it.</p>
      <button class="btn-primary" onclick={() => ui.show('upload')}>Upload your first resume</button>
    </div>
  {:else}
    {#if staleCount > 0}
      <div
        class="mb-2 flex flex-wrap items-center justify-between gap-2 rounded border border-amber-400 bg-amber-50 px-3 py-1.5 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
      >
        <span>Rankings stale for {staleCount} job{staleCount === 1 ? '' : 's'} — this resume changed since they were scored.</span>
        <span class="flex items-center gap-2">
          {#if startSync.error}
            <span class="font-mono text-xs text-red-600 dark:text-red-400" role="alert" data-testid="rerank-error">{startSync.error.message}</span>
          {/if}
          <button class="btn-primary" disabled={startSync.isPending} onclick={() => rerank(activeResume.id)}>Re-rank</button>
        </span>
      </div>
    {/if}
    {#key activeResume.id}
      <JobTable resumeId={activeResume.id} />
    {/key}
  {/if}
</main>

{#if ui.activeResumeId !== null && ui.selectedJobId !== null}
  <JobDrawer resumeId={ui.activeResumeId} jobId={ui.selectedJobId} {resumes} onclose={() => (ui.selectedJobId = null)} />
{/if}

{#if ui.openModal === 'provider'}<ProviderSettings />{/if}
{#if ui.openModal === 'upload'}<ResumeUpload />{/if}
{#if ui.openModal === 'resume-edit' && activeResume}<ResumeEdit resume={activeResume} />{/if}
{#if ui.openModal === 'watchlist'}<Watchlist />{/if}
