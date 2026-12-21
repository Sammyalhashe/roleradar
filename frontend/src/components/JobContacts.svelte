<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { JobContactsOut } from '../api/types'
  import { queryKeys } from '../lib/queries'

  type Contact = JobContactsOut['contacts'][number]

  let { resumeId, jobId }: { resumeId: number; jobId: number } = $props()

  const client = useQueryClient()
  const key = $derived(queryKeys.contacts(jobId))
  const found = createQuery(() => ({
    queryKey: key,
    queryFn: () => api.jobContacts(jobId),
    refetchInterval: (query: { state: { data?: JobContactsOut | null } }) =>
      query.state.data?.status === 'pending' ? 3000 : false,
  }))
  const start = createMutation(() => ({
    mutationFn: (force: boolean) => api.findJobContacts(jobId, force),
    onSuccess: (data) => client.setQueryData(key, data),
  }))
  const draft = createMutation(() => ({
    mutationFn: (contact: Contact) => api.draftContactMessage(resumeId, jobId, contact.name, contact.title),
    onSuccess: (data, contact) => {
      messages[contact.name] = data
    },
  }))

  let messages = $state<Record<string, { subject: string; body: string }>>({})
  let copiedName = $state<string | null>(null)

  const ROLE_LABEL: Record<string, string> = { hiring_manager: 'hiring manager', recruiter: 'recruiter', team_member: 'team member' }

  async function copy(name: string) {
    await navigator.clipboard.writeText(messages[name]!.body)
    copiedName = name
    setTimeout(() => (copiedName = null), 2000)
  }
</script>

<section class="space-y-3 rounded border border-zinc-200 p-3 dark:border-zinc-800" data-testid="contacts-section">
  <div class="flex items-center justify-between">
    <h3 class="label !mb-0">Contacts</h3>
    {#if found.data && found.data.status !== 'pending'}
      <button class="btn font-mono text-xs" data-testid="contacts-refresh" disabled={start.isPending} onclick={() => start.mutate(true)}>
        {found.data.status === 'failed' ? 'Retry' : 'Refresh'}
      </button>
    {/if}
  </div>

  {#if found.isPending}
    <p class="text-xs text-zinc-500">Loading…</p>
  {:else if !found.data}
    <p class="text-xs text-zinc-500">
      Looks for the likely hiring manager and recruiter, with sources. Runs only when you ask, and uses a few web searches.
    </p>
    <button class="btn-primary" data-testid="contacts-start" disabled={start.isPending} onclick={() => start.mutate(false)}>
      Find hiring manager
    </button>
  {:else if found.data.status === 'pending'}
    <p class="text-xs text-zinc-500" data-testid="contacts-pending" aria-live="polite">Searching for people… this can take a minute or two.</p>
  {:else}
    {#if found.data.status === 'failed'}
      <p class="text-red-500" role="alert" data-testid="contacts-error">{found.data.error ?? 'Search failed'}</p>
    {/if}

    {#if found.data.contacts.length > 0}
      <ul class="space-y-3">
        {#each found.data.contacts as contact (contact.name)}
          <li class="space-y-1 text-sm" data-testid="contact">
            <div>
              <span class="font-semibold">{contact.name}</span>
              {#if contact.title}<span class="text-zinc-500">, {contact.title}</span>{/if}
            </div>
            <div class="flex flex-wrap items-center gap-1.5 text-xs">
              <span class="rounded bg-zinc-200 px-1 font-mono dark:bg-zinc-800">{ROLE_LABEL[contact.role]}</span>
              <span class="rounded bg-sky-100 px-1 font-mono text-sky-800 dark:bg-sky-950 dark:text-sky-200">{contact.confidence}</span>
              {#if contact.unverified}<span class="text-amber-500" title="The provider did not cite this source">unverified</span>{/if}
              {#if contact.profile_url}
                <a class="text-sky-600 hover:underline dark:text-sky-400" href={contact.profile_url} target="_blank" rel="noreferrer">Profile</a>
              {/if}
              <a class="text-sky-600 hover:underline dark:text-sky-400" href={contact.source_url} target="_blank" rel="noreferrer">Source</a>
              {#if contact.email}<span class="font-mono">{contact.email}</span>{/if}
            </div>
            {#if contact.why}<p class="text-xs text-zinc-500">{contact.why}</p>{/if}

            {#if messages[contact.name]}
              {@const message = messages[contact.name]!}
              <input class="input text-xs" aria-label="Subject" bind:value={message.subject} />
              <textarea class="input h-40 text-xs" aria-label="Message to {contact.name}" bind:value={message.body}></textarea>
              <button class="btn text-xs" onclick={() => copy(contact.name)}>{copiedName === contact.name ? 'Copied' : 'Copy'}</button>
            {:else}
              <button class="btn text-xs" disabled={draft.isPending} onclick={() => draft.mutate(contact)}>
                {draft.isPending && draft.variables?.name === contact.name ? 'Drafting…' : 'Draft message'}
              </button>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}

    {#if found.data.email_pattern}
      <p class="text-xs text-zinc-500" data-testid="contacts-email-pattern">
        Email format (guess): <span class="font-mono">{found.data.email_pattern}</span>
      </p>
    {/if}

    {#each found.data.notes as note (note)}
      <p class="text-xs text-zinc-500" data-testid="contacts-note">{note}</p>
    {/each}
  {/if}

  {#each [start.error, draft.error] as error, index (index)}
    {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
  {/each}
</section>
