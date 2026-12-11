<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import { parseTags } from '../lib/format'
  import { queryKeys } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import Modal from './Modal.svelte'

  const client = useQueryClient()
  const defaults = createQuery(() => ({ queryKey: queryKeys.resumeDefaults, queryFn: api.resumeDefaults }))

  let source = $state<'file' | 'url'>('file')
  let file = $state<File | null>(null)
  let url = $state('')
  let label = $state('')
  let tags = $state('')
  let context = $state('')
  let contextEdited = $state(false)

  $effect(() => {
    if (defaults.data && !contextEdited) context = defaults.data.standing_context ?? ''
  })

  const upload = createMutation(() => ({
    mutationFn: async () => {
      const fields = { label: label.trim(), trackTags: parseTags(tags), standingContext: context }
      if (source === 'file') return [await api.uploadResume({ file: file!, ...fields })]
      return api.importResumeUrl({
        url: url.trim(),
        label: fields.label,
        track_tags: fields.trackTags,
        standing_context: fields.standingContext,
      })
    },
    onSuccess: async (created) => {
      await client.invalidateQueries({ queryKey: queryKeys.resumes })
      if (created[0]) ui.selectTab(created[0].id)
      ui.closeModal()
    },
  }))

  const hasSource = $derived(source === 'file' ? file !== null : /^https?:\/\/\S+$/.test(url.trim()))
  const canSubmit = $derived(hasSource && label.trim() !== '' && !upload.isPending)
</script>

<Modal title="Upload resume" onclose={() => ui.closeModal()}>
  <form
    class="space-y-3"
    onsubmit={(event) => {
      event.preventDefault()
      if (canSubmit) upload.mutate()
    }}
  >
    <div class="flex gap-1" role="radiogroup" aria-label="Resume source">
      {#each [['file', 'File'], ['url', 'URL']] as [value, text] (value)}
        <button
          type="button"
          role="radio"
          aria-checked={source === value}
          class={source === value ? 'btn-primary' : 'btn'}
          data-testid="resume-source-{value}"
          onclick={() => (source = value as 'file' | 'url')}>{text}</button
        >
      {/each}
    </div>
    {#if source === 'file'}
      <div>
        <label class="label" for="resume-file">File (.pdf .tex .md .txt)</label>
        <input
          id="resume-file"
          class="input"
          type="file"
          accept=".pdf,.tex,.md,.txt"
          data-testid="resume-file-input"
          onchange={(event) => (file = event.currentTarget.files?.[0] ?? null)}
        />
      </div>
    {:else}
      <div>
        <label class="label" for="resume-url">Resume URL</label>
        <input
          id="resume-url"
          class="input"
          type="url"
          placeholder="https://resume.example.com"
          data-testid="resume-url-input"
          bind:value={url}
        />
        <p class="mt-1 text-xs text-zinc-500">
          A PDF link, or a page: every PDF it embeds or links becomes its own resume. Re-fetched on every sync.
        </p>
      </div>
    {/if}
    <div>
      <label class="label" for="resume-label">Label</label>
      <input
        id="resume-label"
        class="input"
        list="resume-label-suggestions"
        data-testid="resume-label-input"
        bind:value={label}
      />
      <datalist id="resume-label-suggestions">
        {#each defaults.data?.suggested_labels ?? [] as suggestion (suggestion)}<option value={suggestion}></option>{/each}
      </datalist>
    </div>
    <div>
      <label class="label" for="resume-tags">Track tags (comma separated)</label>
      <input id="resume-tags" class="input" placeholder="systems, infra" data-testid="resume-tags-input" bind:value={tags} />
    </div>
    <div>
      <label class="label" for="resume-context">Standing candidate context</label>
      <textarea
        id="resume-context"
        class="input h-40 font-mono text-xs"
        data-testid="resume-context-input"
        bind:value={context}
        oninput={() => (contextEdited = true)}
      ></textarea>
    </div>
    {#if upload.error}<p class="text-red-500" role="alert">{upload.error.message}</p>{/if}
    <div class="flex justify-end gap-2">
      <button type="button" class="btn" onclick={() => ui.closeModal()}>Cancel</button>
      <button type="submit" class="btn-primary" data-testid="resume-upload-submit" disabled={!canSubmit}>
        {upload.isPending ? (source === 'url' ? 'Importing…' : 'Uploading…') : source === 'url' ? 'Import' : 'Upload'}
      </button>
    </div>
  </form>
</Modal>
