<script lang="ts">
  import { untrack } from 'svelte'
  import { createMutation, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { ResumeOut } from '../api/types'
  import { formatDate, parseTags } from '../lib/format'
  import { queryKeys, useStartSync } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import Modal from './Modal.svelte'

  let { resume }: { resume: ResumeOut } = $props()

  const client = useQueryClient()
  const startSync = useStartSync()

  const initial = untrack(() => ({
    label: resume.label,
    tags: resume.track_tags.join(', '),
    context: resume.standing_context,
    preferences: resume.learned_preferences ?? '',
  }))
  let label = $state(initial.label)
  let tags = $state(initial.tags)
  let context = $state(initial.context)
  let preferences = $state(initial.preferences)
  let savedPreferences = $state(initial.preferences)
  let replacement = $state<File | null>(null)
  let pastedSample = $state('')
  let sampleFile = $state<File | null>(null)
  let confirmingDelete = $state(false)

  const refreshResumes = () => client.invalidateQueries({ queryKey: queryKeys.resumes })

  const save = createMutation(() => ({
    mutationFn: () =>
      api.updateResume(resume.id, {
        label: label.trim(),
        track_tags: parseTags(tags),
        standing_context: context,
        ...(preferences !== savedPreferences ? { learned_preferences: preferences } : {}),
        ...(pastedSample.trim() ? { cover_letter_sample: pastedSample } : {}),
      }),
    onSuccess: async () => {
      await refreshResumes()
      ui.closeModal()
    },
  }))
  const replaceFile = createMutation(() => ({
    mutationFn: (file: File) => api.replaceResumeFile(resume.id, file),
    onSuccess: refreshResumes,
  }))
  const uploadSample = createMutation(() => ({
    mutationFn: (file: File) => api.uploadCoverLetterSample(resume.id, file),
    onSuccess: refreshResumes,
  }))
  const clearSample = createMutation(() => ({
    mutationFn: () => api.clearCoverLetterSample(resume.id),
    onSuccess: refreshResumes,
  }))
  const refresh = createMutation(() => ({
    mutationFn: async () => {
      const before = resume.content_hash
      const updated = await api.refreshResume(resume.id)
      return { changed: updated.content_hash !== before }
    },
    onSuccess: refreshResumes,
  }))
  const refreshPreferences = createMutation(() => ({
    mutationFn: async () => {
      if (preferences !== savedPreferences) await api.updateResume(resume.id, { learned_preferences: preferences })
      return api.refreshPreferences(resume.id)
    },
    onSuccess: async (updated) => {
      preferences = savedPreferences = updated.learned_preferences ?? ''
      await refreshResumes()
    },
  }))
  const remove = createMutation(() => ({
    mutationFn: () => api.deleteResume(resume.id),
    onSuccess: async () => {
      ui.activeResumeId = null
      await refreshResumes()
      ui.closeModal()
    },
  }))

  function rerank() {
    startSync.mutate(
      { scrape: false, discover: false, rank: true, resume_ids: [resume.id] },
      { onSuccess: () => ui.closeModal() },
    )
  }
</script>

<Modal title="Edit resume: {resume.label}" onclose={() => ui.closeModal()}>
  <div class="space-y-3">
    {#if (resume.stale_ranking_count ?? 0) > 0}
      <div class="flex items-center justify-between rounded border border-amber-400 bg-amber-50 p-2 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100">
        <span>Rankings stale ({resume.stale_ranking_count})</span>
        <span class="flex items-center gap-2">
          {#if startSync.error}
            <span class="text-xs text-red-600 dark:text-red-400" role="alert" data-testid="edit-rerank-error">{startSync.error.message}</span>
          {/if}
          <button class="btn-primary" disabled={startSync.isPending} onclick={rerank}>Re-rank</button>
        </span>
      </div>
    {/if}

    <div>
      <label class="label" for="edit-label">Label</label>
      <input id="edit-label" class="input" bind:value={label} />
    </div>
    <div>
      <label class="label" for="edit-tags">Track tags (comma separated)</label>
      <input id="edit-tags" class="input" bind:value={tags} />
    </div>
    <div>
      <label class="label" for="edit-context">Standing candidate context</label>
      <textarea id="edit-context" class="input h-40 font-mono text-xs" bind:value={context}></textarea>
    </div>

    <div>
      <label class="label" for="edit-preferences">Learned preferences</label>
      <textarea id="edit-preferences" data-testid="edit-learned-preferences" class="input h-28 font-mono text-xs" bind:value={preferences}></textarea>
      <div class="mt-1 flex flex-wrap items-center justify-between gap-2 text-xs text-zinc-500">
        <span data-testid="edit-feedback-count">
          {resume.feedback_count ?? 0} new {resume.feedback_count === 1 ? 'rating' : 'ratings'} ·
          {resume.preferences_updated_at ? `Updated ${formatDate(resume.preferences_updated_at)}` : 'Never updated'}
        </span>
        <button
          class="btn whitespace-nowrap"
          data-testid="edit-preferences-refresh"
          disabled={!resume.feedback_count || refreshPreferences.isPending}
          onclick={() => refreshPreferences.mutate()}
        >
          {refreshPreferences.isPending ? 'Updating…' : 'Update from feedback'}
        </button>
      </div>
    </div>

    {#if resume.source_url}
      <div class="rounded border border-zinc-200 p-2 dark:border-zinc-800">
        <p class="label">Imported from URL (re-fetched on every sync)</p>
        <div class="flex items-center gap-2">
          <a class="min-w-0 flex-1 truncate text-sky-600 hover:underline dark:text-sky-400" href={resume.source_url} target="_blank" rel="noreferrer" data-testid="resume-source-url">
            {resume.source_url}
          </a>
          <button class="btn whitespace-nowrap" data-testid="resume-refresh" disabled={refresh.isPending} onclick={() => refresh.mutate()}>
            {refresh.isPending ? 'Refreshing…' : 'Refresh from URL'}
          </button>
        </div>
        {#if refresh.isSuccess}
          <p class="mt-1 text-xs text-emerald-500" data-testid="resume-refresh-result">{refresh.data.changed ? 'Updated from URL.' : 'Already up to date.'}</p>
        {/if}
      </div>
    {:else}
    <div class="rounded border border-zinc-200 p-2 dark:border-zinc-800">
      <p class="label">Current file: {resume.filename}</p>
      <div class="flex flex-wrap items-center gap-2">
        <input
          class="input"
          type="file"
          accept=".pdf,.tex,.md,.txt"
          aria-label="Replacement file"
          onchange={(event) => (replacement = event.currentTarget.files?.[0] ?? null)}
        />
        <button class="btn whitespace-nowrap" disabled={!replacement || replaceFile.isPending} onclick={() => replacement && replaceFile.mutate(replacement)}>
          Replace file
        </button>
      </div>
      {#if replaceFile.isSuccess}<p class="mt-1 text-xs text-emerald-500">File replaced.</p>{/if}
    </div>
    {/if}

    <div class="rounded border border-zinc-200 p-2 dark:border-zinc-800" data-testid="cover-letter-sample">
      <p class="label">Sample cover letter (optional)</p>
      <p class="mb-1 text-xs text-zinc-500">When set, generated cover letters imitate its style.</p>
      {#if resume.has_cover_letter_sample}
        <div class="mb-2 text-xs" data-testid="cover-letter-sample-current">
          <p class="font-semibold">{resume.cover_letter_sample_filename ?? 'Pasted sample'}</p>
          <p class="whitespace-pre-wrap font-mono text-zinc-500">{resume.cover_letter_sample_preview}</p>
        </div>
      {/if}
      <textarea
        class="input h-24 font-mono text-xs"
        placeholder="Paste a sample cover letter (applied on Save)"
        aria-label="Pasted sample cover letter"
        bind:value={pastedSample}
      ></textarea>
      <div class="mt-2 flex flex-wrap items-center gap-2">
        <input
          class="input"
          type="file"
          accept=".pdf,.docx,.md,.txt"
          aria-label="Sample cover letter file"
          onchange={(event) => (sampleFile = event.currentTarget.files?.[0] ?? null)}
        />
        <button class="btn whitespace-nowrap" disabled={!sampleFile || uploadSample.isPending} onclick={() => sampleFile && uploadSample.mutate(sampleFile)}>
          Upload file
        </button>
        {#if resume.has_cover_letter_sample}
          <button class="btn whitespace-nowrap" disabled={clearSample.isPending} onclick={() => clearSample.mutate()}>Clear</button>
        {/if}
      </div>
      {#if uploadSample.isSuccess}<p class="mt-1 text-xs text-emerald-500">Sample uploaded.</p>{/if}
    </div>

    {#each [save.error, refreshPreferences.error, replaceFile.error, refresh.error, remove.error, uploadSample.error, clearSample.error] as error, index (index)}
      {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
    {/each}

    <div class="flex flex-wrap items-center justify-between gap-2">
      {#if confirmingDelete}
        <span class="flex items-center gap-2">
          Delete this resume and its rankings?
          <button class="btn-danger" disabled={remove.isPending} onclick={() => remove.mutate()}>Confirm delete</button>
          <button class="btn" onclick={() => (confirmingDelete = false)}>No</button>
        </span>
      {:else}
        <button class="btn-danger" onclick={() => (confirmingDelete = true)}>Delete</button>
      {/if}
      <button class="btn-primary" disabled={save.isPending || label.trim() === ''} onclick={() => save.mutate()}>Save</button>
    </div>
  </div>
</Modal>
