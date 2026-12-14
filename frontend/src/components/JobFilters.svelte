<script lang="ts">
  import { JOB_STATUSES, WORK_MODES, type JobSort } from '../api/types'
  import type { JobView, LocationScope } from '../api/client'
  import { WORK_MODE_LABELS } from '../lib/format'
  import { countActiveFilters, jobCountLine, toggleValue, type TabFilters } from '../lib/viewState'

  interface Props {
    filters: TabFilters
    categories: string[]
    searchText: string
    counts: { total: number; ranked: number; pool: number } | null
    onchange: (patch: Partial<TabFilters>) => void
    onsearch: (text: string) => void
  }

  let { filters, categories, searchText, counts, onchange, onsearch }: Props = $props()

  const SORT_LABELS: Record<JobSort, string> = {
    fit: 'Fit score',
    comp: 'Compensation',
    posted: 'Recently posted',
    company: 'Company',
  }

  const VIEWS: { value: JobView; label: string }[] = [
    { value: 'matches', label: 'Matches' },
    { value: 'all', label: 'All' },
  ]

  const activeCount = $derived(countActiveFilters(filters))
  let panelOpen = $state(false)

  function updateMinScore(raw: string) {
    const parsed = raw === '' ? null : Number(raw)
    onchange({ minScore: parsed !== null && Number.isFinite(parsed) ? parsed : null })
  }
</script>

<div class="mb-2 flex flex-wrap items-center gap-x-4 gap-y-2 font-mono text-xs">
  <input
    id="job-search"
    class="input max-md:basis-full md:!w-56"
    type="search"
    placeholder="search title, company…  ( / )"
    aria-label="Search jobs"
    value={searchText}
    oninput={(event) => onsearch(event.currentTarget.value)}
  />

  <div class="flex" role="group" aria-label="View">
    {#each VIEWS as { value, label } (value)}
      {@const active = filters.view === value}
      <button
        class="border px-2 py-1 first:rounded-l last:rounded-r {active
          ? 'border-sky-500 bg-sky-500 text-white'
          : 'border-zinc-300 dark:border-zinc-700'}"
        aria-pressed={active}
        data-testid="view-{value}"
        onclick={() => onchange({ view: value })}>{label}</button
      >
    {/each}
  </div>

  <label class="flex items-center gap-1">
    <span class="max-md:sr-only">sort</span>
    <select
      class="input !w-auto max-md:!w-32"
      data-testid="sort-select"
      value={filters.sort}
      onchange={(event) => onchange({ sort: event.currentTarget.value as JobSort })}
    >
      {#each Object.entries(SORT_LABELS) as [value, label] (value)}
        <option {value}>{label}</option>
      {/each}
    </select>
  </label>

  <button
    class="btn font-mono md:hidden"
    data-testid="filters-toggle"
    aria-expanded={panelOpen}
    onclick={() => (panelOpen = !panelOpen)}
  >
    Filters{activeCount > 0 ? ` (${activeCount})` : ''}
  </button>

  <div
    class="contents max-md:gap-3 max-md:rounded max-md:border max-md:border-zinc-200 max-md:p-3 max-md:dark:border-zinc-800 {panelOpen
      ? 'max-md:flex max-md:w-full max-md:flex-col'
      : 'max-md:hidden'}"
  >
    <label class="flex items-center gap-1">
      min
      <input
        class="input !w-16"
        type="number"
        min="0"
        max="100"
        aria-label="Minimum score"
        value={filters.minScore ?? ''}
        onchange={(event) => updateMinScore(event.currentTarget.value)}
      />
    </label>

    <fieldset class="flex items-center gap-2 max-md:flex-wrap">
      <legend class="sr-only">Work mode</legend>
      {#each WORK_MODES as mode (mode)}
        <label class="flex items-center gap-1">
          <input
            type="checkbox"
            data-testid="filter-mode-{mode}"
            checked={filters.workModes.includes(mode)}
            onchange={() => onchange({ workModes: toggleValue(filters.workModes, mode) })}
          />
          {WORK_MODE_LABELS[mode]}
        </label>
      {/each}
    </fieldset>

    <fieldset class="flex items-center gap-2 max-md:flex-wrap">
      <legend class="sr-only">Status</legend>
      {#each JOB_STATUSES as status (status)}
        <label class="flex items-center gap-1">
          <input
            type="checkbox"
            data-testid="filter-status-{status}"
            checked={filters.status.includes(status)}
            onchange={() => onchange({ status: toggleValue(filters.status, status) })}
          />
          {status}
        </label>
      {/each}
    </fieldset>

    <label class="flex items-center gap-1">
      location
      <select
        data-testid="filter-location-scope"
        value={filters.locationScope}
        onchange={(event) => onchange({ locationScope: event.currentTarget.value as LocationScope })}
      >
        <option value="any">Any</option>
        <option value="nyc_or_remote">NYC + Remote</option>
        <option value="nyc">NYC only</option>
        <option value="remote">Remote only</option>
      </select>
    </label>

    <label class="flex items-center gap-1" title="Show jobs removed by the title prefilter">
      <input
        type="checkbox"
        checked={filters.includeExcluded}
        onchange={(event) => onchange({ includeExcluded: event.currentTarget.checked })}
      />
      show filtered
    </label>
  </div>

  {#if counts !== null}
    <span class="ml-auto text-zinc-500" data-testid="job-count">{jobCountLine(filters.view, counts)}</span>
  {/if}
</div>

{#if categories.length > 0}
  <div class="mb-2 flex flex-wrap items-center gap-1 font-mono text-xs {panelOpen ? '' : 'max-md:hidden'}">
    <span class="text-zinc-500">track</span>
    {#each categories as category (category)}
      {@const active = filters.categories.includes(category)}
      <button
        class="rounded border px-1.5 py-0.5 max-md:px-2.5 max-md:py-1.5 {active
          ? 'border-sky-500 bg-sky-500 text-white'
          : 'border-zinc-300 dark:border-zinc-700'}"
        aria-pressed={active}
        data-testid="filter-category"
        data-category={category}
        onclick={() => onchange({ categories: toggleValue(filters.categories, category) })}>{category}</button
      >
    {/each}
  </div>
{/if}
