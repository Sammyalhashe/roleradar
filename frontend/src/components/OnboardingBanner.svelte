<script lang="ts">
  import type { AppStatus } from '../api/types'
  import { ui } from '../lib/ui.svelte'

  let { status }: { status: AppStatus } = $props()

  const step = $derived(
    !status.ai_configured ? 'provider' : status.resume_count === 0 ? 'resume' : status.company_count === 0 ? 'companies' : null,
  )
</script>

{#if step === 'provider'}
  <div
    data-testid="ai-onboarding"
    class="flex flex-wrap items-center justify-between gap-3 border-b border-amber-400 bg-amber-100 px-4 py-3 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
  >
    <div>
      <p class="font-semibold">Step 1 of 3: No AI provider configured</p>
      <p class="text-xs">
        Scraping works without AI. Ranking jobs against your resumes and discovering companies needs a provider
        (local model, OpenRouter, Anthropic, OpenAI, Venice, or a CLI). You pay for your own AI usage.
      </p>
    </div>
    <button class="btn-primary" data-testid="onboarding-setup-btn" onclick={() => ui.show('provider')}>
      Set up AI provider
    </button>
  </div>
{:else if step}
  <div
    data-testid="onboarding-{step}"
    class="flex flex-wrap items-center justify-between gap-3 border-b border-sky-300 bg-sky-50 px-4 py-3 text-sky-900 dark:border-sky-800 dark:bg-sky-950 dark:text-sky-100"
  >
    {#if step === 'resume'}
      <p class="font-semibold">Step 2 of 3: Upload a resume to rank jobs against</p>
      <button class="btn-primary" onclick={() => ui.show('upload')}>Upload a resume</button>
    {:else}
      <p class="font-semibold">Step 3 of 3: Choose the companies to watch</p>
      <button class="btn-primary" data-testid="onboarding-companies-btn" onclick={() => ui.show('watchlist')}>
        Open the watchlist
      </button>
    {/if}
  </div>
{/if}
