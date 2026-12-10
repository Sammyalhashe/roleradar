<script lang="ts">
  import type { Snippet } from 'svelte'

  interface Props {
    title: string
    onclose: () => void
    closeTestId?: string
    wide?: boolean
    children: Snippet
  }

  let { title, onclose, closeTestId, wide = false, children }: Props = $props()
</script>

<svelte:window onkeydown={(event) => event.key === 'Escape' && onclose()} />

<div class="fixed inset-0 z-40 flex items-start justify-center overflow-y-auto bg-black/50 p-4 pt-12">
  <button class="absolute inset-0 cursor-default" aria-label="Close dialog" tabindex="-1" onclick={onclose}></button>
  <div
    role="dialog"
    aria-modal="true"
    aria-label={title}
    class="relative w-full rounded-lg border border-zinc-300 bg-white shadow-xl dark:border-zinc-700 dark:bg-zinc-900 {wide
      ? 'max-w-5xl'
      : 'max-w-xl'}"
  >
    <header class="flex items-center justify-between border-b border-zinc-200 px-4 py-2 dark:border-zinc-800">
      <h2 class="font-mono text-sm font-semibold">{title}</h2>
      <button class="btn" data-testid={closeTestId} aria-label="Close" onclick={onclose}>Close</button>
    </header>
    <div class="p-4">{@render children()}</div>
  </div>
</div>
