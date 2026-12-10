<script lang="ts">
  import type { ResumeOut } from '../api/types'
  import { theme } from '../lib/theme.svelte'
  import { ui } from '../lib/ui.svelte'
  import ResumeTabs from './ResumeTabs.svelte'
  import SyncStatus from './SyncStatus.svelte'

  let { resumes, aiConfigured }: { resumes: ResumeOut[]; aiConfigured: boolean } = $props()
</script>

<header
  class="sticky top-0 z-20 flex flex-wrap items-center gap-3 border-b border-zinc-200 bg-white/95 px-3 py-1.5 backdrop-blur dark:border-zinc-800 dark:bg-zinc-950/95"
>
  <span class="font-mono text-sm font-bold tracking-tight text-sky-500">RoleRadar</span>
  <div class="min-w-0 flex-1">
    <ResumeTabs {resumes} />
  </div>
  <SyncStatus {aiConfigured} />
  <button class="btn" onclick={() => ui.show('watchlist')}>Watchlist</button>
  <button class="btn" data-testid="open-provider-settings" onclick={() => ui.show('provider')}>AI Settings</button>
  <button
    class="btn font-mono"
    aria-label="Toggle theme"
    title="Toggle light/dark"
    onclick={() => theme.toggle()}>{theme.dark ? '☀' : '☾'}</button
  >
</header>
