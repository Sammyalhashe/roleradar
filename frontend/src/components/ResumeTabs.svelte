<script lang="ts">
  import { createMutation, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { ResumeOut } from '../api/types'
  import { media } from '../lib/media.svelte'
  import { queryKeys } from '../lib/queries'
  import { moveItem } from '../lib/reorder'
  import { ui } from '../lib/ui.svelte'

  let { resumes }: { resumes: ResumeOut[] } = $props()

  const client = useQueryClient()
  const reorder = createMutation(() => ({
    mutationFn: (ids: number[]) => api.reorderResumes(ids),
    onSuccess: (ordered) => client.setQueryData(queryKeys.resumes, ordered),
  }))

  let dragIndex = $state<number | null>(null)

  function move(from: number, to: number) {
    const ids = moveItem(
      resumes.map((resume) => resume.id),
      from,
      to,
    )
    if (ids.some((id, index) => id !== resumes[index]?.id)) reorder.mutate(ids)
  }

  function drop(to: number) {
    if (dragIndex !== null) move(dragIndex, to)
    dragIndex = null
  }
</script>

<div class="flex items-center gap-1">
  <div role="tablist" aria-label="Resumes" class="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
    {#each resumes as resume, index (resume.id)}
      {@const selected = resume.id === ui.activeResumeId}
      <div class="flex items-center">
        {#if selected && resumes.length > 1}
          <button
            class="px-1 font-mono text-zinc-500 hover:text-sky-500 disabled:opacity-30 max-md:min-w-9 max-md:py-2"
            aria-label="Move tab left"
            disabled={index === 0}
            onclick={() => move(index, index - 1)}>‹</button
          >
        {/if}
        <button
          role="tab"
          data-testid="resume-tab"
          data-resume-id={resume.id}
          aria-selected={selected}
          draggable="true"
          ondragstart={() => (dragIndex = index)}
          ondragover={(event) => event.preventDefault()}
          ondrop={() => drop(index)}
          class="whitespace-nowrap rounded-t border-b-2 px-3 py-1.5 font-mono text-sm {selected
            ? 'border-sky-500 bg-zinc-200 font-semibold dark:bg-zinc-800'
            : 'border-transparent text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-800'}"
          onclick={() => ui.selectTab(resume.id)}
        >
          {resume.label}
          {#if (resume.stale_ranking_count ?? 0) > 0}
            <span class="ml-1 text-amber-500" title="Rankings stale">●</span>
          {/if}
        </button>
        {#if selected}
          {#if resumes.length > 1}
            <button
              class="px-1 font-mono text-zinc-500 hover:text-sky-500 disabled:opacity-30 max-md:min-w-9 max-md:py-2"
              aria-label="Move tab right"
              disabled={index === resumes.length - 1}
              onclick={() => move(index, index + 1)}>›</button
            >
          {/if}
          <button
            class="px-1 text-zinc-500 hover:text-sky-500 max-md:min-w-9 max-md:py-2"
            aria-label="Edit resume"
            title="Edit resume"
            onclick={() => ui.show('resume-edit')}>✎</button
          >
        {/if}
      </div>
    {/each}
    {#if !media.isPhone}
      <button class="btn ml-1 whitespace-nowrap font-mono" data-testid="upload-resume-btn" onclick={() => ui.show('upload')}>
        + Upload Resume
      </button>
    {/if}
  </div>
  {#if media.isPhone}
    <button class="btn shrink-0 font-mono" data-testid="upload-resume-btn" aria-label="Upload resume" onclick={() => ui.show('upload')}>+</button>
  {/if}
</div>
