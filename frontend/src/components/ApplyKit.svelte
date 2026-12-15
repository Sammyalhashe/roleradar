<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { ApplyKitOut, ApplyQuestion } from '../api/types'
  import { queryKeys, useSetJobStatus } from '../lib/queries'

  let { resumeId, jobId, applied }: { resumeId: number; jobId: number; applied: boolean } = $props()

  type Value = string | string[]
  const GROUPS: { title: string; groups: ApplyQuestion['group'][] }[] = [
    { title: 'Standard fields', groups: ['standard'] },
    { title: 'Questions', groups: ['custom'] },
    { title: 'Location', groups: ['location'] },
    { title: 'Voluntary self-identification', groups: ['demographic', 'compliance'] },
  ]

  const client = useQueryClient()
  const key = $derived(queryKeys.applyKit(resumeId, jobId))
  const kit = createQuery(() => ({
    queryKey: key,
    queryFn: () => api.applyKit(resumeId, jobId),
    refetchInterval: (query: { state: { data?: ApplyKitOut | null } }) =>
      query.state.data?.status === 'pending' ? 3000 : false,
  }))
  const store = (data: ApplyKitOut) => client.setQueryData(key, data)
  const prepare = createMutation(() => ({
    mutationFn: (force: boolean) => api.prepareApplyKit(resumeId, jobId, force),
    onSuccess: (data) => {
      store(data)
      drafts = {}
    },
  }))
  const save = createMutation(() => ({
    mutationFn: (answers: Record<string, Value>) => api.saveApplyKit(resumeId, jobId, answers),
    onSuccess: (data) => {
      store(data)
      drafts = {}
    },
  }))
  const setStatus = useSetJobStatus()

  let drafts = $state<Record<string, Value>>({})
  let copied = $state<string | null>(null)

  const same = (a: Value, b: Value) => (Array.isArray(a) && Array.isArray(b) ? a.join('\n') === b.join('\n') : a === b)
  const saved = (data: ApplyKitOut, question: ApplyQuestion): Value => data.answers[question.key]?.value ?? ''
  const current = (data: ApplyKitOut, question: ApplyQuestion): Value => drafts[question.key] ?? saved(data, question)
  const changes = $derived(
    kit.data
      ? Object.fromEntries(
          kit.data.questions
            .filter((q) => q.key in drafts && !same(drafts[q.key]!, saved(kit.data!, q)))
            .map((q) => [q.key, drafts[q.key]!]),
        )
      : {},
  )
  const hasChanges = $derived(Object.keys(changes).length > 0)
  const anyEdited = $derived(Object.values(kit.data?.answers ?? {}).some((answer) => answer.edited))

  function display(question: ApplyQuestion, value: Value): string {
    const labelOf = (v: string) => question.options.find((o) => o.value === v)?.label ?? v
    return Array.isArray(value) ? value.map(labelOf).join(', ') : question.kind === 'select' ? labelOf(value) : value
  }

  function setDraft(question: ApplyQuestion, value: Value) {
    drafts = { ...drafts, [question.key]: value }
  }

  async function copy(id: string, text: string) {
    await navigator.clipboard.writeText(text)
    copied = id
    setTimeout(() => (copied = null), 2000)
  }

  function copyAll(data: ApplyKitOut) {
    const lines = data.questions
      .filter((q) => q.kind !== 'file')
      .map((q) => [q.label, display(q, current(data, q))] as const)
      .filter(([, text]) => text.trim() !== '')
      .map(([label, text]) => `${label}: ${text}`)
    return copy('all', lines.join('\n'))
  }

  const questionsIn = (data: ApplyKitOut, groups: ApplyQuestion['group'][]) =>
    data.questions.filter((q) => groups.includes(q.group))
</script>

<section class="space-y-3 rounded border border-zinc-200 p-3 dark:border-zinc-800" data-testid="apply-kit-section">
  <h3 class="label !mb-0">Apply kit</h3>

  {#if kit.isPending}
    <p class="text-xs text-zinc-500">Loading…</p>
  {:else if !kit.data}
    <p class="text-xs text-zinc-500">
      Fetches this job’s application questions and drafts answers from your applicant profile and resume. Nothing is submitted.
    </p>
    <button class="btn-primary" data-testid="apply-kit-start" disabled={prepare.isPending} onclick={() => prepare.mutate(false)}>
      Prepare apply kit
    </button>
  {:else if kit.data.status === 'pending'}
    <p class="text-xs text-zinc-500" data-testid="apply-kit-pending" aria-live="polite">Preparing your apply kit…</p>
  {:else if kit.data.status === 'failed'}
    <p class="text-red-500" role="alert" data-testid="apply-kit-error">{kit.data.error ?? 'Preparation failed'}</p>
    <button class="btn" data-testid="apply-kit-retry" disabled={prepare.isPending} onclick={() => prepare.mutate(false)}>Retry</button>
  {:else}
    {@const data = kit.data}
    {#if data.stale}
      <p class="text-xs text-amber-500" data-testid="apply-kit-stale">
        The posting, your profile or this resume changed since the kit was prepared. Regenerate to refresh it.
      </p>
    {/if}
    {#if data.coverage_note}
      <p class="text-xs text-zinc-500" data-testid="apply-kit-note">{data.coverage_note}</p>
    {/if}

    {#each GROUPS as { title, groups } (title)}
      {@const questions = questionsIn(data, groups)}
      {#if questions.length > 0}
        <div class="space-y-2">
          <h4 class="font-mono text-xs font-semibold text-zinc-600 dark:text-zinc-300">{title}</h4>
          {#each questions as question (question.key)}
            {@const answer = data.answers[question.key]}
            {@const text = display(question, current(data, question))}
            {@const untouched = !(question.key in drafts)}
            {@const needsYou = !!answer?.needs_you && untouched}
            {@const flagged = answer?.confidence === 'low' && !answer.needs_you && untouched}
            <div
              class="space-y-1 rounded p-1.5 {needsYou
                ? 'border-2 border-rose-500 bg-rose-50 dark:bg-rose-950'
                : flagged
                  ? 'border border-amber-400 bg-amber-50 dark:border-amber-700 dark:bg-amber-950'
                  : ''}"
              data-testid="apply-kit-question-{question.key}"
            >
              <label class="label !mb-0 !normal-case" for="apply-kit-{question.key}">
                {question.label}{#if question.required}<span class="text-red-500" aria-label="required"> *</span>{/if}
              </label>
              {#if question.kind === 'file'}
                {@const href = data.files[question.key]}
                {#if href}
                  <a class="btn inline-block" data-testid="apply-kit-file-{question.key}" {href} target="_blank" rel="noopener noreferrer">
                    Open file ↗
                  </a>
                {:else}
                  <p class="text-xs text-zinc-500" data-testid="apply-kit-file-{question.key}">Not available yet. Write a cover letter below.</p>
                {/if}
              {:else}
                <div class="flex items-start gap-2">
                  {#if question.kind === 'textarea'}
                    <textarea
                      id="apply-kit-{question.key}"
                      class="input h-28 text-xs"
                      data-testid="apply-kit-answer-{question.key}"
                      value={current(data, question) as string}
                      oninput={(event) => setDraft(question, event.currentTarget.value)}
                    ></textarea>
                  {:else if question.kind === 'select' || question.kind === 'multiselect'}
                    {@const chosen = [current(data, question)].flat()}
                    <select
                      id="apply-kit-{question.key}"
                      class="input"
                      multiple={question.kind === 'multiselect'}
                      data-testid="apply-kit-answer-{question.key}"
                      onchange={(event) => {
                        const picked = [...event.currentTarget.selectedOptions].map((o) => o.value)
                        setDraft(question, question.kind === 'multiselect' ? picked : (picked[0] ?? ''))
                      }}
                    >
                      {#if question.kind === 'select'}<option value="" selected={chosen.every((v) => v === '')}>—</option>{/if}
                      {#each question.options as option (option.value)}
                        <option value={option.value} selected={chosen.includes(option.value)}>{option.label}</option>
                      {/each}
                    </select>
                  {:else}
                    <input
                      id="apply-kit-{question.key}"
                      class="input"
                      data-testid="apply-kit-answer-{question.key}"
                      value={current(data, question) as string}
                      oninput={(event) => setDraft(question, event.currentTarget.value)}
                    />
                  {/if}
                  <button class="btn shrink-0 text-xs" data-testid="apply-kit-copy-{question.key}" disabled={text.trim() === ''} onclick={() => copy(question.key, text)}>
                    {copied === question.key ? 'Copied' : 'Copy'}
                  </button>
                </div>
                {#if needsYou}
                  <p class="text-xs font-semibold text-rose-700 dark:text-rose-300" data-testid="apply-kit-needs-you-{question.key}">
                    {answer?.note || 'Read and tick this yourself'}
                  </p>
                {:else if flagged}
                  <p class="text-xs text-amber-700 dark:text-amber-300" data-testid="apply-kit-low-{question.key}">
                    {answer?.note || 'Check this answer.'}
                  </p>
                {/if}
              {/if}
            </div>
          {/each}
        </div>
      {/if}
    {/each}

    <div class="flex flex-wrap items-center gap-2">
      <button class="btn-primary" data-testid="apply-kit-save" disabled={!hasChanges || save.isPending} onclick={() => save.mutate(changes)}>
        {save.isPending ? 'Saving…' : 'Save edits'}
      </button>
      <button class="btn" data-testid="apply-kit-copy-all" onclick={() => copyAll(data)}>{copied === 'all' ? 'Copied' : 'Copy all'}</button>
      {#if data.apply_url}
        <a class="btn" data-testid="apply-kit-open" href={data.apply_url} target="_blank" rel="noopener noreferrer">Open application ↗</a>
      {/if}
      <button
        class="btn"
        data-testid="apply-kit-mark-applied"
        disabled={applied || setStatus.isPending}
        onclick={() => setStatus.mutate({ resumeId, jobId, status: 'applied' })}
      >
        {applied ? 'Applied' : 'Mark applied'}
      </button>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <button class="btn font-mono text-xs" data-testid="apply-kit-regenerate" disabled={prepare.isPending} onclick={() => prepare.mutate(false)}>
        Regenerate
      </button>
      {#if anyEdited}
        <button class="btn font-mono text-xs" data-testid="apply-kit-regenerate-force" disabled={prepare.isPending} onclick={() => confirm('Discard your edits and regenerate?') && prepare.mutate(true)}>
          Discard my edits and regenerate
        </button>
      {/if}
    </div>
  {/if}

  {#each [prepare.error, save.error, setStatus.error] as error, index (index)}
    {#if error}<p class="text-red-500" role="alert">{error.message}</p>{/if}
  {/each}
</section>
