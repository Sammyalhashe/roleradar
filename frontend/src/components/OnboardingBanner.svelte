<script lang="ts">
  import { ui } from '../lib/ui.svelte'
</script>

<div
  data-testid="ai-onboarding"
  class="flex flex-wrap items-center justify-between gap-3 border-b border-amber-400 bg-amber-100 px-4 py-3 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
>
  <div>
    <p class="font-semibold">No AI provider configured</p>
    <p class="text-xs">
      Scraping works without AI. Ranking jobs against your resumes and discovering companies needs a provider
      (local model, OpenRouter, Anthropic, OpenAI, Venice, or a CLI).
    </p>
  </div>
  <button class="btn-primary" data-testid="onboarding-setup-btn" onclick={() => ui.show('provider')}>
    Set up AI provider
  </button>
</div>
