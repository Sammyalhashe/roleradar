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

<div class="fixed inset-0 z-40 flex items-start justify-center overflow-y-auto bg-black/50 p-4 pt-12 max-md:p-0">
  <button class="absolute inset-0 cursor-default" aria-label="Close dialog" tabindex="-1" onclick={onclose}></button>
  <div
    role="dialog"
    aria-modal="true"
    aria-label={title}
    class="relative w-full rounded-lg border border-zinc-300 bg-white shadow-xl max-md:min-h-dvh max-md:rounded-none max-md:border-0 dark:border-zinc-700 dark:bg-zinc-900 {wide
      ? 'max-w-5xl'
      : 'max-w-xl'}"
  >
    <header
      class="flex items-center justify-between border-b border-zinc-200 px-4 py-2 max-md:sticky max-md:top-0 max-md:z-10 max-md:bg-white max-md:pt-[calc(env(safe-area-inset-top)+0.5rem)] dark:border-zinc-800 max-md:dark:bg-zinc-900"
    >
      <h2 class="font-mono text-sm font-semibold">{title}</h2>
      <button class="btn" data-testid={closeTestId} aria-label="Close" onclick={onclose}>Close</button>
    </header>
    <div class="p-4 max-md:pb-[calc(env(safe-area-inset-bottom)+1rem)]">{@render children()}</div>
  </div>
</div>
