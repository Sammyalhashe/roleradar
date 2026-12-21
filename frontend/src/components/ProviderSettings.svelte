<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { ConnectionTestResult, ProviderCreate, ProviderLoginOut, ProviderOut, ProviderType } from '../api/types'
  import { queryKeys, useMe } from '../lib/queries'
  import { ui } from '../lib/ui.svelte'
  import AppSettingsForm from './AppSettingsForm.svelte'
  import ApplicantProfileForm from './ApplicantProfileForm.svelte'
  import Modal from './Modal.svelte'
  import NotificationSettings from './NotificationSettings.svelte'

  interface ProviderForm {
    id: number | null
    type: ProviderType
    name: string
    base_url: string
    api_key: string
    model: string
    rank_model: string
    review_model: string
    writing_model: string
    web_search: boolean
    timeout_s: number
    concurrency: number
    extra: Record<string, unknown>
    apiKeyMasked: string | null
  }

  const CLI_TYPES: readonly ProviderType[] = ['claude_cli', 'codex_cli']
  const LOGIN_POLL_MS = 1500

  const client = useQueryClient()
  const providers = createQuery(() => ({ queryKey: queryKeys.providers, queryFn: api.providers }))
  const types = createQuery(() => ({ queryKey: queryKeys.providerTypes, queryFn: api.providerTypes }))
  const me = useMe()
  const offeredTypes = $derived((types.data ?? []).filter((info) => me.data?.is_admin || !info.admin_only))

  let form = $state<ProviderForm | null>(null)
  let initialized = false
  let testResult = $state<ConnectionTestResult | null>(null)

  const typeInfo = $derived(types.data?.find((info) => info.type === form?.type))
  const isCli = $derived(form ? CLI_TYPES.includes(form.type) : false)

  function blankForm(): ProviderForm {
    const first = offeredTypes.find((info) => info.available) ?? offeredTypes[0]
    return {
      id: null,
      type: first?.type ?? 'local',
      name: first?.display_name ?? '',
      base_url: first?.default_base_url ?? '',
      api_key: '',
      model: first?.default_model ?? '',
      rank_model: '',
      review_model: '',
      writing_model: '',
      web_search: false,
      timeout_s: 120,
      concurrency: 4,
      extra: {},
      apiKeyMasked: null,
    }
  }

  function formFrom(provider: ProviderOut): ProviderForm {
    return {
      id: provider.id,
      type: provider.type,
      name: provider.name,
      base_url: provider.base_url ?? '',
      api_key: '',
      model: provider.model,
      rank_model: provider.rank_model ?? '',
      review_model: provider.review_model ?? '',
      writing_model: provider.writing_model ?? '',
      web_search: provider.web_search ?? false,
      timeout_s: provider.timeout_s ?? 120,
      concurrency: provider.concurrency ?? 4,
      extra: { ...(provider.extra ?? {}) },
      apiKeyMasked: provider.api_key_masked,
    }
  }

  $effect(() => {
    if (initialized || !providers.data || !types.data) return
    initialized = true
    const active = providers.data.find((provider) => provider.is_active) ?? providers.data[0]
    form = active ? formFrom(active) : blankForm()
  })

  function select(provider: ProviderOut) {
    form = formFrom(provider)
    testResult = null
  }

  function startNew() {
    form = blankForm()
    testResult = null
  }

  function changeType(next: ProviderType) {
    if (!form) return
    const previous = types.data?.find((info) => info.type === form!.type)
    const info = types.data?.find((entry) => entry.type === next)
    if (form.name === '' || form.name === previous?.display_name) form.name = info?.display_name ?? ''
    if (form.model === '' || form.model === previous?.default_model) form.model = info?.default_model ?? ''
    form.type = next
    form.base_url = info?.default_base_url ?? ''
    form.extra = {}
    testResult = null
  }

  function toCreate(current: ProviderForm, activate: boolean): ProviderCreate {
    return {
      type: current.type,
      name: current.name.trim(),
      base_url: CLI_TYPES.includes(current.type) ? null : current.base_url.trim() || null,
      model: current.model.trim(),
      rank_model: current.rank_model.trim() || null,
      review_model: current.review_model.trim() || null,
      writing_model: current.writing_model.trim() || null,
      web_search: current.web_search,
      timeout_s: Number(current.timeout_s),
      concurrency: Number(current.concurrency),
      extra: current.extra,
      api_key: current.api_key || null,
      activate,
    }
  }

  const refreshProviders = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: queryKeys.providers }),
      client.invalidateQueries({ queryKey: queryKeys.status }),
    ])

  const test = createMutation(() => ({
    mutationFn: (current: ProviderForm) =>
      current.id === null ? api.testUnsavedProvider(toCreate(current, false)) : api.testSavedProvider(current.id),
    onSuccess: (result) => (testResult = result),
    onError: (error) => (testResult = { ok: false, message: error.message }),
  }))

  const save = createMutation(() => ({
    mutationFn: async (current: ProviderForm) => {
      if (current.id === null) {
        const hasActive = providers.data?.some((provider) => provider.is_active) ?? false
        return api.createProvider(toCreate(current, !hasActive))
      }
      const fields = toCreate(current, false)
      return api.updateProvider(current.id, {
        name: fields.name,
        base_url: fields.base_url,
        model: fields.model,
        rank_model: fields.rank_model,
        review_model: fields.review_model,
        writing_model: fields.writing_model,
        web_search: fields.web_search,
        timeout_s: fields.timeout_s,
        concurrency: fields.concurrency,
        extra: fields.extra,
        api_key: current.api_key || undefined,
      })
    },
    onSuccess: async (saved) => {
      await refreshProviders()
      form = formFrom(saved)
    },
  }))

  const activate = createMutation(() => ({
    mutationFn: (id: number) => api.activateProvider(id),
    onSuccess: refreshProviders,
  }))

  const remove = createMutation(() => ({
    mutationFn: (id: number) => api.deleteProvider(id),
    onSuccess: async () => {
      await refreshProviders()
      form = blankForm()
    },
  }))

  const loginId = $derived(isCli && form?.id != null ? form.id : null)
  const login = createQuery(() => ({
    queryKey: queryKeys.providerLogin(loginId ?? 0),
    queryFn: () => api.providerLogin(loginId!),
    enabled: loginId !== null,
    refetchInterval: (query) => (query.state.data?.status === 'pending' ? LOGIN_POLL_MS : false),
  }))
  let pastedCode = $state('')

  const setLogin = (id: number, state: ProviderLoginOut) => client.setQueryData(queryKeys.providerLogin(id), state)

  const signIn = createMutation(() => ({
    mutationFn: (id: number) => api.startProviderLogin(id),
    onSuccess: (state, id) => {
      pastedCode = ''
      setLogin(id, state)
    },
  }))

  const submitCode = createMutation(() => ({
    mutationFn: ({ id, code }: { id: number; code: string }) => api.submitProviderLoginCode(id, code),
    onSuccess: (state, { id }) => {
      pastedCode = ''
      setLogin(id, state)
    },
  }))

  const signOut = createMutation(() => ({
    mutationFn: (id: number) => api.cancelProviderLogin(id),
    onSuccess: (_, id) => client.invalidateQueries({ queryKey: queryKeys.providerLogin(id) }),
  }))

  const canSubmit = $derived(form !== null && form.name.trim() !== '' && form.model.trim() !== '')

  function setExtra(key: string, value: string) {
    if (form) form.extra = { ...form.extra, [key]: value }
  }
</script>

<Modal title="AI provider settings" wide closeTestId="provider-modal-close" onclose={() => ui.closeModal()}>
  <div class="grid gap-6 md:grid-cols-[14rem_1fr]">
    <aside>
      <h3 class="label">Providers</h3>
      <ul class="space-y-1">
        {#each providers.data ?? [] as provider (provider.id)}
          <li>
            <button
              class="w-full rounded border px-2 py-1 text-left text-xs {form?.id === provider.id
                ? 'border-sky-500 bg-sky-500/10'
                : 'border-zinc-300 dark:border-zinc-700'}"
              onclick={() => select(provider)}
            >
              <span class="font-medium">{provider.name}</span>
              {#if provider.is_active}<span class="chip ml-1 !bg-emerald-600 !text-white">active</span>{/if}
              <span class="block font-mono text-[11px] text-zinc-500">{provider.type} · {provider.model}</span>
            </button>
          </li>
        {:else}
          <li class="text-xs text-zinc-500">none configured</li>
        {/each}
      </ul>
      <button class="btn mt-2 w-full" onclick={startNew}>+ New provider</button>
    </aside>

    {#if form}
      <form
        class="space-y-3"
        onsubmit={(event) => {
          event.preventDefault()
          if (form && canSubmit) save.mutate(form)
        }}
      >
        <div class="grid grid-cols-2 gap-3 max-md:grid-cols-1">
          <div>
            <label class="label" for="prov-type">Type</label>
            <select
              id="prov-type"
              class="input"
              data-testid="provider-type"
              value={form.type}
              disabled={form.id !== null}
              onchange={(event) => changeType(event.currentTarget.value as ProviderType)}
            >
              {#each offeredTypes as info (info.type)}
                <option value={info.type} disabled={!info.available}>
                  {info.display_name}{info.available ? '' : ` (unavailable: ${info.unavailable_reason ?? 'n/a'})`}
                </option>
              {/each}
            </select>
          </div>
          <div>
            <label class="label" for="prov-name">Name</label>
            <input id="prov-name" class="input" data-testid="provider-name" bind:value={form.name} />
          </div>
        </div>

        {#if !isCli}
          <div>
            <label class="label" for="prov-url">Base URL</label>
            <input id="prov-url" class="input font-mono" data-testid="provider-base-url" bind:value={form.base_url} />
          </div>
          <div>
            <label class="label" for="prov-key">
              API key{typeInfo?.requires_api_key ? '' : ' (optional)'}
              {#if form.apiKeyMasked}· stored: <span class="font-mono normal-case">{form.apiKeyMasked}</span> (leave blank to keep){/if}
            </label>
            <input
              id="prov-key"
              class="input font-mono"
              type="password"
              autocomplete="off"
              data-testid="provider-api-key"
              bind:value={form.api_key}
            />
          </div>
        {/if}

        <div>
          <label class="label" for="prov-model">Model</label>
          <input id="prov-model" class="input font-mono" data-testid="provider-model" bind:value={form.model} />
        </div>

        <div class="grid grid-cols-3 gap-3 max-md:grid-cols-1">
          <div>
            <label class="label" for="prov-rank-model">Ranking model (blank = main model)</label>
            <input id="prov-rank-model" class="input font-mono" data-testid="provider-rank-model" bind:value={form.rank_model} />
          </div>
          <div>
            <label class="label" for="prov-review-model">Review model (blank = off)</label>
            <input id="prov-review-model" class="input font-mono" data-testid="provider-review-model" bind:value={form.review_model} />
          </div>
          <div>
            <label class="label" for="prov-writing-model">Writing model (blank = main model)</label>
            <input id="prov-writing-model" class="input font-mono" data-testid="provider-writing-model" bind:value={form.writing_model} />
          </div>
        </div>
        <p class="text-xs text-zinc-500" data-testid="provider-task-models-hint">
          Changing the ranking model re-ranks your jobs with it. The review model re-checks top matches after ranking.
        </p>

        {#if isCli}
          <div class="space-y-2 rounded border border-zinc-300 p-3 dark:border-zinc-700" data-testid="provider-signin">
            {#if form.type === 'claude_cli'}
              <ol class="list-decimal space-y-1 pl-5 text-xs text-zinc-600 dark:text-zinc-400">
                <li>You need a Claude Pro or Max plan.</li>
                <li>Save this provider, then click <strong>Sign in</strong>.</li>
                <li>Open the link and sign in to claude.ai with your account.</li>
                <li>claude.ai then shows a code. Copy it, paste it here and click <strong>Submit</strong>.</li>
                <li>Click <strong>Test connection</strong> to check. Usage counts against your plan's limits.</li>
              </ol>
            {:else}
              <ol class="list-decimal space-y-1 pl-5 text-xs text-zinc-600 dark:text-zinc-400">
                <li>You need a ChatGPT Plus, Pro, Business or Enterprise plan.</li>
                <li>Save this provider, then click <strong>Sign in</strong>.</li>
                <li>Open the link, sign in with your ChatGPT account and enter the code shown here.
                  If it refuses the code, turn on device code sign-in for Codex in ChatGPT under Settings → Security, then try again.</li>
                <li>This page switches to <em>Signed in</em> once you approve. Usage counts against your plan's limits.</li>
              </ol>
            {/if}
            {#if form.id === null}
              <p class="text-xs text-zinc-500">Save the provider, then sign in with your subscription.</p>
            {:else if login.data}
              {@const state = login.data}
              {@const savedId = form.id}
              {#if state.status === 'pending'}
                <p class="text-xs">
                  Open
                  <a class="font-mono text-sky-600 underline dark:text-sky-400" href={state.url} target="_blank" rel="noopener noreferrer">{state.url}</a>
                  and sign in.
                </p>
                {#if state.user_code}
                  <p class="text-xs">Enter this code: <span class="font-mono text-base" data-testid="provider-signin-code">{state.user_code}</span></p>
                  <p class="text-xs text-zinc-500">Waiting for approval…</p>
                {/if}
                {#if state.needs_code}
                  <label class="label" for="prov-signin-paste">Paste the code from claude.ai</label>
                  <div class="flex gap-2">
                    <input id="prov-signin-paste" class="input font-mono" data-testid="provider-signin-paste" autocomplete="off" bind:value={pastedCode} />
                    <button
                      type="button"
                      class="btn-primary"
                      data-testid="provider-signin-submit"
                      disabled={pastedCode.trim() === '' || submitCode.isPending}
                      onclick={() => submitCode.mutate({ id: savedId, code: pastedCode.trim() })}>Submit</button
                    >
                  </div>
                {/if}
                <button type="button" class="btn" disabled={signOut.isPending} onclick={() => signOut.mutate(savedId)}>Cancel</button>
              {:else}
                <p class="text-xs" data-testid="provider-signin-status">{state.signed_in ? 'Signed in' : 'Not signed in'}</p>
                {#if state.error}<p class="text-xs text-red-500" role="alert">{state.error}</p>{/if}
                {#if state.signed_in}
                  <button
                    type="button"
                    class="btn"
                    data-testid="provider-signout-btn"
                    disabled={signOut.isPending}
                    onclick={() => confirm('Sign out and forget this subscription login?') && signOut.mutate(savedId)}>Sign out</button
                  >
                {:else}
                  <button type="button" class="btn-primary" data-testid="provider-signin-btn" disabled={signIn.isPending} onclick={() => signIn.mutate(savedId)}>
                    {signIn.isPending ? 'Starting…' : 'Sign in'}
                  </button>
                {/if}
              {/if}
              {#if signIn.error}<p class="text-xs text-red-500" role="alert">{signIn.error.message}</p>{/if}
              {#if submitCode.error}<p class="text-xs text-red-500" role="alert">{submitCode.error.message}</p>{/if}
            {:else}
              <p class="text-xs text-zinc-500">Checking sign-in…</p>
            {/if}
          </div>
        {/if}

        <div class="grid grid-cols-3 gap-3 max-md:grid-cols-1">
          <label class="flex items-center gap-2 self-end pb-1">
            <input type="checkbox" data-testid="provider-web-search" bind:checked={form.web_search} />
            Web search
          </label>
          <div>
            <label class="label" for="prov-timeout">Timeout (s)</label>
            <input id="prov-timeout" class="input" type="number" min="5" max="1800" bind:value={form.timeout_s} />
          </div>
          <div>
            <label class="label" for="prov-concurrency">Concurrency</label>
            <input id="prov-concurrency" class="input" type="number" min="1" max="64" bind:value={form.concurrency} />
          </div>
        </div>
        {#if form.web_search && typeInfo && !typeInfo.supports_web_search}
          <p class="text-xs text-amber-500">This provider type does not advertise web-search support.</p>
        {/if}

        {#if form.type === 'openrouter'}
          <div>
            <label class="label" for="prov-web-mode">Web search mode</label>
            <select
              id="prov-web-mode"
              class="input"
              value={String(form.extra.web_mode ?? 'suffix')}
              onchange={(event) => setExtra('web_mode', event.currentTarget.value)}
            >
              <option value="suffix">Model suffix (:online)</option>
              <option value="plugin">Web plugin</option>
            </select>
          </div>
        {:else if form.type === 'openai'}
          <div>
            <label class="label" for="prov-api-mode">OpenAI API</label>
            <select
              id="prov-api-mode"
              class="input"
              value={String(form.extra.api_mode ?? 'responses')}
              onchange={(event) => setExtra('api_mode', event.currentTarget.value)}
            >
              <option value="responses">Responses API</option>
              <option value="chat">Chat Completions</option>
            </select>
          </div>
        {/if}

        {#if testResult}
          <p
            data-testid="provider-test-result"
            role="status"
            class="rounded border p-2 font-mono text-xs {testResult.ok
              ? 'border-emerald-500 text-emerald-600 dark:text-emerald-400'
              : 'border-red-500 text-red-600 dark:text-red-400'}"
          >
            {testResult.ok ? 'Connected (OK)' : 'Failed'} — {testResult.message}{testResult.latency_ms != null
              ? ` · ${testResult.latency_ms} ms`
              : ''}
          </p>
        {/if}
        {#if save.error}<p class="text-red-500" role="alert">{save.error.message}</p>{/if}
        {#if remove.error}<p class="text-red-500" role="alert">{remove.error.message}</p>{/if}

        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="btn" data-testid="provider-test-btn" disabled={test.isPending} onclick={() => form && test.mutate(form)}>
            {test.isPending ? 'Testing…' : 'Test Connection'}
          </button>
          <button type="submit" class="btn-primary" data-testid="provider-save-btn" disabled={!canSubmit || save.isPending}>
            Save
          </button>
          {#if form.id !== null}
            {@const savedId = form.id}
            {@const isActive = providers.data?.find((provider) => provider.id === savedId)?.is_active}
            <button type="button" class="btn" disabled={isActive || activate.isPending} onclick={() => activate.mutate(savedId)}>
              {isActive ? 'Active' : 'Activate'}
            </button>
            <button
              type="button"
              class="btn-danger ml-auto"
              disabled={remove.isPending}
              onclick={() => confirm(`Delete provider “${form?.name}”?`) && remove.mutate(savedId)}>Delete</button
            >
          {/if}
        </div>
      </form>
    {:else}
      <p class="font-mono text-zinc-500">loading…</p>
    {/if}
  </div>

  <hr class="my-5 border-zinc-200 dark:border-zinc-800" />
  <NotificationSettings />

  <hr class="my-5 border-zinc-200 dark:border-zinc-800" />
  <AppSettingsForm />

  <hr class="my-5 border-zinc-200 dark:border-zinc-800" />
  <ApplicantProfileForm />
</Modal>
