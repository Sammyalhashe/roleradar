<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { CoverLetterOut, CoverLetterRequest } from '../api/types'
  import { queryKeys } from '../lib/queries'

  let { resumeId, jobId, hasSample }: { resumeId: number; jobId: number; hasSample: boolean } = $props()

  const client = useQueryClient()
  const key = $derived(queryKeys.coverLetter(resumeId, jobId))
  const letter = createQuery(() => ({
    queryKey: key,
    queryFn: () => api.coverLetter(resumeId, jobId),
    refetchInterval: (query: { state: { data?: CoverLetterOut | null } }) =>
      query.state.data?.status === 'pending' ? 3000 : false,
  }))
  const store = (data: CoverLetterOut) => client.setQueryData(key, data)
  const write = createMutation(() => ({
    mutationFn: (request: CoverLetterRequest) => api.writeCoverLetter(resumeId, jobId, request),
    onSuccess: (data) => {
      store(data)
      notes = ''
      confirming = false
    },
  }))
  const save = createMutation(() => ({
    mutationFn: () => api.saveCoverLetter(resumeId, jobId, draft),
    onSuccess: store,
  }))

  let draft = $state('')
  let loadedBody: string | null = null
  let notes = $state('')
  let confirming = $state(false)
  let copied = $state(false)

  $effect(() => {
    const body = letter.data?.status === 'ready' ? letter.data.body : null
    if (body !== null && body !== loadedBody) {
      loadedBody = body
      draft = body
    }
  })

  const dirty = $derived(letter.data?.status === 'ready' && draft !== letter.data.body)

  function regenerate() {
    if ((letter.data?.edited || dirty) && !confirming) {
      confirming = true
      return
    }
    write.mutate({ instructions: notes.trim() || undefined, force: true })
  }

  async function copy() {
    await navigator.clipboard.writeText(draft)
    copied = true
    setTimeout(() => (copied = false), 2000)
  }
</script>

<section class="space-y-3 rounded border border-zinc-200 p-3 dark:border-zinc-800" data-testid="cover-letter-section">
  <h3 class="label !mb-0">Cover letter</h3>

  {#if letter.isPending}
    <p class="text-xs text-zinc-500">Loading…</p>
  {:else if !letter.data}
    <p class="text-xs text-zinc-500" data-testid="cover-letter-hint">
      {hasSample
        ? 'Written from this resume, in the style of your sample cover letter.'
        : 'Written from this resume in the AI’s own style. Add a sample cover letter in Edit resume to have it imitate yours.'}
    </p>
    <button class="btn-primary" data-testid="cover-letter-start" disabled={write.isPending} onclick={() => write.mutate({ force: false })}>
      Write cover letter
    </button>
  {:else if letter.data.status === 'pending'}
    <p class="text-xs text-zinc-500" data-testid="cover-letter-pending" aria-live="polite">Writing your cover letter…</p>
  {:else if letter.data.status === 'failed'}
    <p class="text-red-500" role="alert" data-testid="cover-letter-error">{letter.data.error ?? 'Generation failed'}</p>
    <button class="btn" data-testid="cover-letter-retry" disabled={write.isPending} onclick={() => write.mutate({ force: true })}>
      Retry
    </button>
  {:else}
    {#if letter.data.stale}
      <p class="text-xs text-amber-500" data-testid="cover-letter-stale">
        The posting or this resume changed since the letter was written. Regenerate to refresh it.
      </p>
    {/if}
    <textarea class="input h-72 font-mono text-xs" aria-label="Cover letter" data-testid="cover-letter-body" bind:value={draft}></textarea>
    <div class="flex flex-wrap items-center gap-2">
      <button class="btn-primary" data-testid="cover-letter-save" disabled={!dirty || save.isPending} onclick={() => save.mutate()}>
        {save.isPending ? 'Saving…' : 'Save'}
      </button>
      <button class="btn" data-testid="cover-letter-copy" onclick={copy}>{copied ? 'Copied' : 'Copy'}</button>
      <a class="btn" data-testid="cover-letter-docx" href={api.coverLetterDownloadUrl(resumeId, jobId, 'docx')} download>Download .docx</a>
      <a class="btn" data-testid="cover-letter-pdf" href={api.coverLetterDownloadUrl(resumeId, jobId, 'pdf')} download>Download .pdf</a>
    </div>
    {#if dirty}<p class="text-xs text-zinc-500">Downloads use the saved text. Save first to include your changes.</p>{/if}
    <div class="flex flex-wrap items-center gap-2">
      <input
        class="input min-w-0 flex-1"
        placeholder="Notes, e.g. shorter, lead with the gateway work"
        aria-label="Regenerate notes"
        data-testid="cover-letter-notes"
        bind:value={notes}
      />
      <button class="btn font-mono text-xs" data-testid="cover-letter-regenerate" disabled={write.isPending} onclick={regenerate}>
        Regenerate
      </button>
    </div>
    {#if confirming}
      <div class="flex flex-wrap items-center gap-2 text-xs" data-testid="cover-letter-confirm">
        <span>Regenerating replaces your edits. Continue?</span>
        <button class="btn-danger" data-testid="cover-letter-confirm-yes" disabled={write.isPending} onclick={regenerate}>Regenerate</button>
        <button class="btn" data-testid="cover-letter-cancel" onclick={() => (confirming = false)}>Cancel</button>
      </div>
    {/if}
  {/if}

  {#each [write.error, save.error] as error, index (index)}
    {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
  {/each}
</section>
