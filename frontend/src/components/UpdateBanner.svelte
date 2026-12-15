<script lang="ts">
  import { onMount } from 'svelte'
  import { newerBuildDeployed, runningEntry } from '../lib/appVersion'

  let { running = runningEntry() }: { running?: string | null } = $props()
  let available = $state(false)

  // iOS resumes a home-screen app without reloading it, so a deploy is only noticed on return.
  onMount(() => {
    const check = async () => {
      if (document.visibilityState === 'visible' && !available) available = await newerBuildDeployed(running)
    }
    document.addEventListener('visibilitychange', check)
    return () => document.removeEventListener('visibilitychange', check)
  })
</script>

{#if available}
  <div
    data-testid="update-banner"
    class="flex items-center justify-between gap-3 border-b border-sky-400 bg-sky-50 px-4 py-2 text-sky-900 dark:border-sky-800 dark:bg-sky-950 dark:text-sky-100"
  >
    <span>New version available.</span>
    <button class="btn-primary" onclick={() => location.reload()}>Reload</button>
  </div>
{/if}
