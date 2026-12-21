<script lang="ts">
  import type { ResumeOut } from '../api/types'
  import { media } from '../lib/media.svelte'
  import { useMe } from '../lib/queries'
  import { theme } from '../lib/theme.svelte'
  import { ui, type ModalName } from '../lib/ui.svelte'
  import ResumeTabs from './ResumeTabs.svelte'
  import SyncStatus from './SyncStatus.svelte'

  let { resumes, aiConfigured }: { resumes: ResumeOut[]; aiConfigured: boolean } = $props()

  const me = useMe()
  let menuOpen = $state(false)

  function showFromMenu(modal: ModalName) {
    menuOpen = false
    ui.show(modal)
  }
</script>

<svelte:window onkeydown={(event) => event.key === 'Escape' && (menuOpen = false)} />

{#if media.isPhone}
  <header
    class="pt-safe sticky top-0 z-20 border-b border-zinc-200 bg-white/95 backdrop-blur dark:border-zinc-800 dark:bg-zinc-950/95"
  >
    <div class="flex items-center gap-2 px-3 py-1.5">
      <span class="font-mono text-sm font-bold tracking-tight text-sky-500">RoleRadar</span>
      <div class="min-w-0 flex-1">
        <SyncStatus {aiConfigured} />
      </div>
      <button
        class="btn font-mono"
        data-testid="topbar-menu-btn"
        aria-label="Menu"
        aria-expanded={menuOpen}
        onclick={() => (menuOpen = !menuOpen)}>⋯</button
      >
    </div>
    <div class="px-3">
      <ResumeTabs {resumes} />
    </div>

    {#if menuOpen}
      <button class="fixed inset-0 z-30 cursor-default" aria-label="Close menu" tabindex="-1" onclick={() => (menuOpen = false)}></button>
      <div
        class="absolute right-2 top-full z-40 mt-1 flex w-44 flex-col gap-1 rounded border border-zinc-300 bg-white p-2 shadow-lg dark:border-zinc-700 dark:bg-zinc-900"
      >
        {#if me.data}
          <span class="truncate px-1 font-mono text-xs text-zinc-500" data-testid="user-email">{me.data.email}</span>
        {/if}
        <button class="btn" data-testid="open-watchlist" onclick={() => showFromMenu('watchlist')}>Watchlist</button>
        <button class="btn" data-testid="open-provider-settings" onclick={() => showFromMenu('provider')}>AI Settings</button>
        <button class="btn font-mono" aria-label="Toggle theme" onclick={() => theme.toggle()}>
          {theme.dark ? '☀ Light theme' : '☾ Dark theme'}
        </button>
      </div>
    {/if}
  </header>
{:else}
  <header
    class="sticky top-0 z-20 flex flex-wrap items-center gap-3 border-b border-zinc-200 bg-white/95 px-3 py-1.5 backdrop-blur dark:border-zinc-800 dark:bg-zinc-950/95"
  >
    <span class="font-mono text-sm font-bold tracking-tight text-sky-500">RoleRadar</span>
    <div class="min-w-0 flex-1">
      <ResumeTabs {resumes} />
    </div>
    <SyncStatus {aiConfigured} />
    {#if me.data}
      <span class="font-mono text-xs text-zinc-500" data-testid="user-email">{me.data.email}</span>
    {/if}
    <button class="btn" onclick={() => ui.show('watchlist')}>Watchlist</button>
    <button class="btn" data-testid="open-provider-settings" onclick={() => ui.show('provider')}>AI Settings</button>
    <button
      class="btn font-mono"
      aria-label="Toggle theme"
      title="Toggle light/dark"
      onclick={() => theme.toggle()}>{theme.dark ? '☀' : '☾'}</button
    >
  </header>
{/if}
