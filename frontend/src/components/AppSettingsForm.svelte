<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { SystemSettings, UserSettings } from '../api/types'
  import { queryKeys, useMe } from '../lib/queries'

  const client = useQueryClient()
  const me = useMe()
  const settings = createQuery(() => ({ queryKey: queryKeys.settings, queryFn: api.settings }))
  const system = createQuery(() => ({
    queryKey: queryKeys.systemSettings,
    queryFn: api.systemSettings,
    enabled: me.data?.is_admin === true,
  }))

  let draft = $state<UserSettings | null>(null)
  let systemDraft = $state<SystemSettings | null>(null)
  let patternsText = $state('')
  let locationsText = $state('')

  const toLines = (text: string) =>
    text
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)

  $effect(() => {
    if (settings.data && !draft) {
      draft = { ...settings.data }
      patternsText = (settings.data.prefilter_exclude_title_patterns ?? []).join('\n')
      locationsText = (settings.data.prefilter_target_locations ?? []).join('\n')
    }
  })

  $effect(() => {
    if (system.data && !systemDraft) systemDraft = { ...system.data }
  })

  const save = createMutation(() => ({
    mutationFn: (current: UserSettings) =>
      api.saveSettings({
        ...current,
        prefilter_exclude_title_patterns: toLines(patternsText),
        prefilter_target_locations: toLines(locationsText),
      }),
    onSuccess: (saved) => client.setQueryData(queryKeys.settings, saved),
  }))

  const saveSystem = createMutation(() => ({
    mutationFn: (current: SystemSettings) =>
      api.saveSystemSettings({ ...current, searxng_url: current.searxng_url?.trim() || null }),
    onSuccess: (saved) => client.setQueryData(queryKeys.systemSettings, saved),
  }))
</script>

<section>
  <h3 class="mb-2 font-mono text-sm font-semibold">Your settings</h3>
  {#if draft}
    <form
      class="grid grid-cols-2 gap-3 max-md:grid-cols-1"
      onsubmit={(event) => {
        event.preventDefault()
        if (draft) save.mutate(draft)
      }}
    >
      <div>
        <label class="label" for="set-comp">Comp baseline (USD)</label>
        <input id="set-comp" class="input" type="number" min="0" bind:value={draft.comp_baseline} />
      </div>
      <div>
        <label class="label" for="set-max-rank">Max jobs ranked per sync</label>
        <input id="set-max-rank" class="input" type="number" min="0" bind:value={draft.max_rank_per_sync} />
      </div>
      <div>
        <label class="label" for="set-max-review">Max jobs reviewed per sync</label>
        <input id="set-max-review" class="input" type="number" min="0" bind:value={draft.max_review_per_sync} />
      </div>
      <div>
        <label class="label" for="set-notify">Notify at fit ≥ (empty = off)</label>
        <input id="set-notify" class="input" type="number" min="0" max="100" bind:value={draft.notify_min_fit} />
      </div>
      <div>
        <label class="label" for="set-min-credit">Minimum AI credit to rank (USD)</label>
        <input id="set-min-credit" class="input" type="number" min="0" step="0.01" bind:value={draft.min_credit_usd} />
      </div>
      <div class="flex flex-col justify-end gap-1">
        <label class="flex items-center gap-2"><input type="checkbox" bind:checked={draft.prefilter_enabled} /> Title prefilter</label>
        <label class="flex items-center gap-2"><input type="checkbox" bind:checked={draft.prefilter_require_engineering} /> Require engineering role</label>
        <label class="flex items-center gap-2"><input type="checkbox" bind:checked={draft.discovery_enabled} /> AI company discovery</label>
      </div>
      <div class="col-span-2 max-md:col-span-1">
        <label class="label" for="set-patterns">Exclude title patterns (one per line)</label>
        <textarea id="set-patterns" class="input h-24 font-mono text-xs" bind:value={patternsText}></textarea>
      </div>
      <div class="col-span-2 max-md:col-span-1">
        <label class="label" for="set-locations">Target locations (one per line, empty = any)</label>
        <textarea id="set-locations" class="input h-20 font-mono text-xs" placeholder="new york&#10;toronto" bind:value={locationsText}></textarea>
      </div>
      <div class="col-span-2 flex items-center justify-end gap-2 max-md:col-span-1">
        {#if save.isSuccess}<span class="text-xs text-emerald-500">Saved.</span>{/if}
        {#if save.error}<span class="text-red-500" role="alert">{save.error.message}</span>{/if}
        <button type="submit" class="btn-primary" disabled={save.isPending}>Save settings</button>
      </div>
    </form>
  {:else if settings.isError}
    <p class="text-red-500" role="alert">{settings.error.message}</p>
  {:else}
    <p class="font-mono text-zinc-500">loading…</p>
  {/if}
</section>

{#if me.data?.is_admin && systemDraft}
  <section class="mt-4" data-testid="system-settings">
    <h3 class="mb-2 font-mono text-sm font-semibold">Server settings (admin)</h3>
    <form
      class="grid grid-cols-2 gap-3 max-md:grid-cols-1"
      onsubmit={(event) => {
        event.preventDefault()
        if (systemDraft) saveSystem.mutate(systemDraft)
      }}
    >
      <div class="col-span-2 max-md:col-span-1">
        <label class="label" for="set-searxng">SearXNG URL</label>
        <input id="set-searxng" class="input font-mono" placeholder="http://localhost:8080" bind:value={systemDraft.searxng_url} />
      </div>
      <div>
        <label class="label" for="set-interval">Sync interval (minutes)</label>
        <input id="set-interval" class="input" type="number" min="0" bind:value={systemDraft.sync_interval_minutes} />
      </div>
      <div>
        <label class="label" for="set-discovery-hours">AI discovery at most every (hours)</label>
        <input id="set-discovery-hours" class="input" type="number" min="0" bind:value={systemDraft.discovery_interval_hours} />
      </div>
      <label class="col-span-2 flex items-center gap-2 max-md:col-span-1"
        ><input type="checkbox" data-testid="set-ashby-form-api" bind:checked={systemDraft.ashby_form_api} /> Read Ashby application questions (unofficial API)</label
      >
      <div class="col-span-2 flex items-center justify-end gap-2 max-md:col-span-1">
        {#if saveSystem.isSuccess}<span class="text-xs text-emerald-500">Saved.</span>{/if}
        {#if saveSystem.error}<span class="text-red-500" role="alert">{saveSystem.error.message}</span>{/if}
        <button type="submit" class="btn-primary" disabled={saveSystem.isPending}>Save server settings</button>
      </div>
    </form>
  </section>
{/if}
