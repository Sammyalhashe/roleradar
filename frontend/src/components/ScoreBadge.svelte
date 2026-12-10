<script lang="ts">
  import { scoreStyle } from '../lib/score'

  let { score, testId }: { score: number | null | undefined; testId?: string } = $props()
  const style = $derived(scoreStyle(score))
</script>

<span
  data-testid={testId}
  class="inline-block min-w-8 rounded px-1.5 py-0.5 text-center font-mono text-xs font-bold {style.badge}"
  title={style.label}
>
  {score ?? '—'}
</span>
