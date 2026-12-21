<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import { ATS_TYPES, type AtsType, type CompanyOut, type CompanyPriority } from '../api/types'
  import { formatDate } from '../lib/format'
  import { groupBy } from '../lib/group'
  import { queryKeys } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import Modal from './Modal.svelte'

  const client = useQueryClient()
  const companies = createQuery(() => ({ queryKey: queryKeys.companies, queryFn: api.companies }))
  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.companies }),
      client.invalidateQueries({ queryKey: queryKeys.status }),
    ])

  const grouped = $derived(groupBy(companies.data ?? [], (company) => company.category))

  interface CompanyDraft {
    id: number | null
    name: string
    category: string
    ats_type: AtsType
    slug: string
    careers_url: string
  }

  const emptyDraft = (): CompanyDraft => ({ id: null, name: '', category: '', ats_type: 'greenhouse', slug: '', careers_url: '' })
  let draft = $state<CompanyDraft | null>(null)

  function edit(company: CompanyOut) {
    draft = {
      id: company.id,
      name: company.name,
      category: company.category,
      ats_type: company.ats_type as AtsType,
      slug: company.slug ?? '',
      careers_url: company.careers_url ?? '',
    }
  }

  const saveDraft = createMutation(() => ({
    mutationFn: (current: CompanyDraft) => {
      const fields = {
        name: current.name.trim(),
        category: current.category.trim(),
        ats_type: current.ats_type,
        slug: current.slug.trim() || null,
        careers_url: current.careers_url.trim() || null,
      }
      return current.id === null ? api.createCompany({ ...fields, enabled: true, priority: 'normal' }) : api.updateCompany(current.id, fields)
    },
    onSuccess: async () => {
      draft = null
      await refresh()
    },
  }))
  const toggleEnabled = createMutation(() => ({
    mutationFn: (company: CompanyOut) => api.updateCompany(company.id, { enabled: !company.enabled }),
    onSuccess: refresh,
  }))
  const setPriority = createMutation(() => ({
    mutationFn: ({ company, priority }: { company: CompanyOut; priority: CompanyPriority }) =>
      api.updateCompany(company.id, { priority }),
    onSuccess: refresh,
  }))
  const remove = createMutation(() => ({
    mutationFn: (company: CompanyOut) => api.deleteCompany(company.id),
    onSuccess: refresh,
  }))
  const addStarter = createMutation(() => ({
    mutationFn: () => api.addStarterWatchlist(),
    onSuccess: refresh,
  }))
  const verifyAll = createMutation(() => ({
    mutationFn: () => api.verifyCompanies(null),
    onSuccess: refresh,
  }))

  const PRIORITIES: [CompanyPriority, string][] = [
    ['high', 'High'],
    ['normal', 'Normal'],
    ['low', 'Low'],
  ]

  const STATUS_STYLE: Record<string, string> = {
    ok: 'bg-emerald-600 text-white',
    failed: 'bg-red-700 text-white',
    broken: 'bg-red-700 text-white',
  }
  const statusStyle = (status: string) => STATUS_STYLE[status] ?? 'bg-zinc-300 text-zinc-800 dark:bg-zinc-700 dark:text-zinc-200'
</script>

<Modal title="Company watchlist" wide onclose={() => ui.closeModal()}>
  <div class="space-y-3">
    <div class="flex flex-wrap items-center gap-2">
      <button class="btn-primary" onclick={() => (draft = emptyDraft())}>+ Add company</button>
      <button class="btn" disabled={verifyAll.isPending} onclick={() => verifyAll.mutate()}>
        {verifyAll.isPending ? 'Verifying…' : 'Verify all'}
      </button>
      {#if verifyAll.isSuccess}
        <span class="font-mono text-xs text-zinc-500">{Object.entries(verifyAll.data).map(([key, count]) => `${key}: ${count}`).join(' · ')}</span>
      {/if}
      <span class="ml-auto font-mono text-xs text-zinc-500">{companies.data?.length ?? 0} companies</span>
    </div>

    {#if draft}
      <form
        class="grid grid-cols-2 gap-2 rounded border border-sky-500 p-3 md:grid-cols-5"
        onsubmit={(event) => {
          event.preventDefault()
          if (draft) saveDraft.mutate(draft)
        }}
      >
        <div><label class="label" for="co-name">Name</label><input id="co-name" class="input" required bind:value={draft.name} /></div>
        <div><label class="label" for="co-category">Category</label><input id="co-category" class="input" required bind:value={draft.category} /></div>
        <div>
          <label class="label" for="co-ats">ATS</label>
          <select id="co-ats" class="input" bind:value={draft.ats_type}>
            {#each ATS_TYPES as ats (ats)}<option value={ats}>{ats}</option>{/each}
          </select>
        </div>
        <div><label class="label" for="co-slug">Slug</label><input id="co-slug" class="input" bind:value={draft.slug} /></div>
        <div><label class="label" for="co-url">Careers URL</label><input id="co-url" class="input" bind:value={draft.careers_url} /></div>
        <div class="col-span-full flex items-center justify-end gap-2">
          {#if saveDraft.error}<span class="mr-auto text-red-500" role="alert">{saveDraft.error.message}</span>{/if}
          <button type="button" class="btn" onclick={() => (draft = null)}>Cancel</button>
          <button type="submit" class="btn-primary" disabled={saveDraft.isPending}>{draft.id === null ? 'Add' : 'Save'}</button>
        </div>
      </form>
    {/if}

    {#if companies.isError}
      <p class="text-red-500" role="alert">{companies.error.message}</p>
    {/if}

    {#if companies.data?.length === 0 && !draft}
      <div class="rounded border border-dashed border-zinc-300 p-4 text-center dark:border-zinc-700" data-testid="watchlist-empty">
        <p class="mb-2 text-zinc-500">You are not following any companies yet. Add your own, or start from the starter list.</p>
        <button class="btn-primary" data-testid="starter-watchlist-btn" disabled={addStarter.isPending} onclick={() => addStarter.mutate()}>
          {addStarter.isPending ? 'Adding…' : 'Add the starter watchlist'}
        </button>
        {#if addStarter.error}<p class="mt-2 text-red-500" role="alert">{addStarter.error.message}</p>{/if}
      </div>
    {/if}

    {#each grouped as [category, members] (category)}
      <section>
        <h3 class="label">{category} ({members.length})</h3>
        <div class="overflow-x-auto">
          <table class="w-full text-left text-xs">
            <tbody>
              {#each members as company (company.id)}
                <tr class="border-t border-zinc-200 dark:border-zinc-800 {company.enabled ? '' : 'opacity-50'}">
                  <td class="w-8 py-1">
                    <input
                      type="checkbox"
                      aria-label="Enable {company.name}"
                      checked={company.enabled}
                      onchange={() => toggleEnabled.mutate(company)}
                    />
                  </td>
                  <td class="py-1 font-medium">
                    {company.name}
                    {#if company.priority === 'high'}
                      <span class="ml-1 rounded bg-sky-600 px-1 py-0.5 font-mono text-[10px] text-white" data-testid="priority-chip">high</span>
                    {/if}
                  </td>
                  <td class="py-1">
                    <select
                      class="input !w-auto !py-0"
                      aria-label="Priority for {company.name}"
                      value={company.priority}
                      onchange={(event) =>
                        setPriority.mutate({ company, priority: event.currentTarget.value as CompanyPriority })}
                    >
                      {#each PRIORITIES as [value, label] (value)}<option {value}>{label}</option>{/each}
                    </select>
                  </td>
                  <td class="py-1 font-mono text-zinc-500 max-md:hidden">{company.ats_type}{company.slug ? `:${company.slug}` : ''}</td>
                  <td class="py-1">
                    <span class="rounded px-1.5 py-0.5 font-mono text-[11px] {statusStyle(company.verify_status)}" title={company.verify_note ?? ''}>
                      {company.verify_status}
                    </span>
                  </td>
                  <td class="whitespace-nowrap py-1 font-mono">{company.job_count ?? 0} jobs</td>
                  <td class="py-1 font-mono text-zinc-500 max-md:hidden">verified {formatDate(company.last_verified_at)}</td>
                  <td class="py-1 text-right">
                    <button class="btn !py-0" onclick={() => edit(company)}>Edit</button>
                    <button
                      class="btn-danger !py-0"
                      onclick={() => confirm(`Delete ${company.name}?`) && remove.mutate(company)}>Delete</button
                    >
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/each}
  </div>
</Modal>
