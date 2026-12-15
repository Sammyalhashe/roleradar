<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { PrepOut } from '../api/types'
  import { queryKeys } from '../lib/queries'

  let { resumeId, jobId }: { resumeId: number; jobId: number } = $props()

  const client = useQueryClient()
  const key = $derived(queryKeys.prep(resumeId, jobId))
  const prep = createQuery(() => ({
    queryKey: key,
    queryFn: () => api.prep(resumeId, jobId),
    refetchInterval: (query: { state: { data?: PrepOut | null } }) =>
      query.state.data?.status === 'pending' ? 3000 : false,
  }))
  const store = (data: PrepOut) => client.setQueryData(key, data)
  const start = createMutation(() => ({
    mutationFn: (force: boolean) => api.startPrep(resumeId, jobId, force),
    onSuccess: store,
  }))
  const tailor = createMutation(() => ({
    mutationFn: () => api.buildPrepFocus(resumeId, jobId),
    onSuccess: store,
  }))

  const DIFFICULTY_CLASS: Record<string, string> = {
    Easy: 'text-emerald-500',
    Medium: 'text-amber-500',
    Hard: 'text-red-500',
  }
</script>

<section class="space-y-3 rounded border border-zinc-200 p-3 dark:border-zinc-800" data-testid="prep-section">
  <div class="flex items-center justify-between">
    <h3 class="label !mb-0">Interview prep</h3>
    {#if prep.data && prep.data.status !== 'pending'}
      <div class="flex items-center gap-2">
        {#if prep.data.status === 'ready'}
          <a class="btn font-mono text-xs" data-testid="prep-download" href={api.prepDownloadUrl(resumeId, jobId)} download>Download PDF ↓</a>
        {/if}
        <button class="btn font-mono text-xs" data-testid="prep-regenerate" disabled={start.isPending} onclick={() => start.mutate(true)}>
          Regenerate
        </button>
      </div>
    {/if}
  </div>

  {#if prep.isPending}
    <p class="text-xs text-zinc-500">Loading…</p>
  {:else if !prep.data}
    <p class="text-xs text-zinc-500">
      Company-tagged LeetCode problems, a concept checklist for this role, and interview questions people reported, with sources.
    </p>
    <button class="btn-primary" data-testid="prep-start" disabled={start.isPending} onclick={() => start.mutate(false)}>
      Prepare interview pack
    </button>
  {:else if prep.data.status === 'pending'}
    <p class="text-xs text-zinc-500" data-testid="prep-pending" aria-live="polite">
      Gathering prep material… web research can take a minute or two.
    </p>
  {:else if prep.data.status === 'failed'}
    <p class="text-red-500" role="alert" data-testid="prep-error">{prep.data.error ?? 'Generation failed'}</p>
  {:else}
    {@const pack = prep.data}
    {#if pack.stale}
      <p class="text-xs text-amber-500">The posting changed since this pack was built. Regenerate to refresh it.</p>
    {/if}

    <div data-testid="prep-focus">
      <h4 class="label">For this resume</h4>
      {#if pack.focus && pack.focus.length > 0}
        {#if pack.focus_stale}<p class="text-xs text-amber-500">The resume changed since this was tailored.</p>{/if}
        <ul class="space-y-1 text-sm">
          {#each pack.focus as item (item.concept)}
            <li><span class="font-semibold">{item.concept}</span>: {item.why} <span class="text-zinc-500">→ {item.action}</span></li>
          {/each}
        </ul>
      {/if}
      {#if !pack.focus || pack.focus_stale}
        <button class="btn mt-1 text-xs" data-testid="prep-tailor" disabled={tailor.isPending} onclick={() => tailor.mutate()}>
          {tailor.isPending ? 'Tailoring…' : 'Tailor to this resume'}
        </button>
      {/if}
    </div>

    {#if pack.concepts.length > 0}
      <div data-testid="prep-concepts">
        <h4 class="label">Concepts to study</h4>
        <ul class="space-y-1 text-sm">
          {#each pack.concepts as concept (concept.concept)}
            <li>
              <span class="font-semibold">{concept.concept}</span>
              {#if concept.priority === 'core'}<span class="ml-1 rounded bg-sky-100 px-1 font-mono text-xs text-sky-800 dark:bg-sky-950 dark:text-sky-200">core</span>{/if}
              <span class="text-zinc-500">{concept.why}</span>
            </li>
          {/each}
        </ul>
      </div>
    {/if}

    {#if pack.questions.length > 0}
      <div data-testid="prep-questions">
        <h4 class="label">Reported questions</h4>
        <ul class="space-y-1 text-sm">
          {#each pack.questions as question (question.question)}
            <li>
              <span class="mr-1 rounded bg-zinc-200 px-1 font-mono text-xs dark:bg-zinc-800">{question.kind.replace('_', ' ')}</span>
              {question.question}
              <a class="text-xs text-sky-600 hover:underline dark:text-sky-400" href={question.source_url} target="_blank" rel="noreferrer">
                {question.source_title}
              </a>
              {#if question.unverified}<span class="text-xs text-amber-500" title="The provider did not cite this source">unverified</span>{/if}
            </li>
          {/each}
        </ul>
      </div>
    {/if}

    {#if pack.leetcode.length > 0}
      <div data-testid="prep-leetcode">
        <h4 class="label">LeetCode (company-tagged)</h4>
        <div class="overflow-x-auto">
          <table class="w-full text-left font-mono text-xs">
            <thead class="text-zinc-500">
              <tr><th class="py-0.5">Problem</th><th>Level</th><th class="text-right">Freq</th><th class="pl-2 max-md:hidden">Topics</th></tr>
            </thead>
            <tbody>
              {#each pack.leetcode as problem (problem.url)}
                <tr class="border-t border-zinc-200 dark:border-zinc-800">
                  <td class="py-0.5"><a class="text-sky-600 hover:underline dark:text-sky-400" href={problem.url} target="_blank" rel="noreferrer">{problem.title}</a></td>
                  <td class={DIFFICULTY_CLASS[problem.difficulty] ?? ''}>{problem.difficulty}</td>
                  <td class="text-right">{problem.frequency.toFixed(0)}</td>
                  <td class="pl-2 text-zinc-500 max-md:hidden">{problem.topics.slice(0, 3).join(', ')}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
        <p class="mt-1 text-xs text-zinc-500">
          From
          {#each Object.entries(pack.leetcode_credits) as [name, url], index (name)}{index > 0 ? ' and ' : ' '}<a class="hover:underline" href={url} target="_blank" rel="noreferrer">{name}</a>{/each}.
        </p>
      </div>
    {/if}

    {#each pack.notes as note (note)}
      <p class="text-xs text-zinc-500" data-testid="prep-note">{note}</p>
    {/each}
  {/if}

  {#each [start.error, tailor.error] as error, index (index)}
    {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
  {/each}
</section>
