<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from '@tanstack/svelte-query'
  import { api } from '../api/client'
  import type { ApplicantProfile } from '../api/types'
  import { queryKeys } from '../lib/queries'

  type TextField = { [K in keyof ApplicantProfile]-?: NonNullable<ApplicantProfile[K]> extends string ? K : never }[keyof ApplicantProfile]
  type ChoiceField = 'requires_sponsorship_us' | 'requires_sponsorship_canada' | 'willing_to_relocate'

  const SECTIONS: { title: string; fields: { field: TextField; label: string }[] }[] = [
    {
      title: 'Identity',
      fields: [
        { field: 'first_name', label: 'First name' },
        { field: 'last_name', label: 'Last name' },
        { field: 'preferred_name', label: 'Preferred name' },
        { field: 'pronouns', label: 'Pronouns' },
        { field: 'email', label: 'Email' },
        { field: 'phone', label: 'Phone' },
        { field: 'location', label: 'City / location' },
      ],
    },
    {
      title: 'Links and current role',
      fields: [
        { field: 'linkedin', label: 'LinkedIn' },
        { field: 'github', label: 'GitHub' },
        { field: 'website', label: 'Website' },
        { field: 'current_company', label: 'Current company' },
        { field: 'current_title', label: 'Current title' },
      ],
    },
    {
      title: 'Work',
      fields: [
        { field: 'work_authorization_us', label: 'Work authorisation (US)' },
        { field: 'work_authorization_canada', label: 'Work authorisation (Canada)' },
        { field: 'notice_period', label: 'Notice period or earliest start' },
        { field: 'salary_expectation', label: 'Salary expectation (only used when a form asks)' },
        { field: 'how_did_you_hear', label: 'How did you hear about us' },
      ],
    },
    {
      title: 'Voluntary self-identification (never sent to the AI)',
      fields: [
        { field: 'eeo_gender', label: 'Gender' },
        { field: 'eeo_race_ethnicity', label: 'Race / ethnicity' },
        { field: 'eeo_hispanic_latino', label: 'Hispanic / Latino' },
        { field: 'eeo_veteran_status', label: 'Veteran status' },
        { field: 'eeo_disability_status', label: 'Disability status' },
      ],
    },
  ]
  const CHOICES: { field: ChoiceField; label: string }[] = [
    { field: 'requires_sponsorship_us', label: 'Requires sponsorship (US)' },
    { field: 'requires_sponsorship_canada', label: 'Requires sponsorship (Canada)' },
    { field: 'willing_to_relocate', label: 'Willing to relocate' },
  ]

  const client = useQueryClient()
  const profile = createQuery(() => ({ queryKey: queryKeys.applicantProfile, queryFn: api.applicantProfile }))

  let draft = $state<ApplicantProfile | null>(null)

  $effect(() => {
    if (profile.data && !draft) {
      draft = { ...profile.data, standard_answers: (profile.data.standard_answers ?? []).map((a) => ({ ...a })) }
    }
  })

  const save = createMutation(() => ({
    mutationFn: (current: ApplicantProfile) =>
      api.saveApplicantProfile({
        ...current,
        standard_answers: (current.standard_answers ?? []).filter((a) => a.question.trim() || a.answer.trim()),
      }),
    onSuccess: (saved) => client.setQueryData(queryKeys.applicantProfile, saved),
  }))
</script>

<section data-testid="applicant-profile">
  <h3 class="mb-2 font-mono text-sm font-semibold">Applicant profile</h3>
  <p class="mb-2 text-xs text-zinc-500">
    Used by the apply kit. Email, phone and self-identification answers are filled in by the app and never sent to the AI.
  </p>
  {#if draft}
    <form
      class="space-y-3"
      onsubmit={(event) => {
        event.preventDefault()
        if (draft) save.mutate(draft)
      }}
    >
      {#each SECTIONS as { title, fields } (title)}
        <fieldset class="grid grid-cols-2 gap-3 max-md:grid-cols-1">
          <legend class="label col-span-2 max-md:col-span-1">{title}</legend>
          {#each fields as item (item.field)}
            <div>
              <label class="label" for="profile-{item.field}">{item.label}</label>
              <input id="profile-{item.field}" class="input" data-testid="profile-{item.field.replaceAll('_', '-')}" bind:value={draft[item.field]} />
            </div>
          {/each}
          {#if title === 'Work'}
            {#each CHOICES as item (item.field)}
              <div>
                <label class="label" for="profile-{item.field}">{item.label}</label>
                <select id="profile-{item.field}" class="input" bind:value={draft[item.field]}>
                  <option value={null}>Not specified</option>
                  <option value={true}>Yes</option>
                  <option value={false}>No</option>
                </select>
              </div>
            {/each}
          {/if}
        </fieldset>
      {/each}

      <fieldset class="space-y-2">
        <legend class="label">Standard answers</legend>
        {#each draft.standard_answers as answer, index (index)}
          <div class="flex items-start gap-2">
            <input class="input" aria-label="Question" placeholder="Question" bind:value={answer.question} />
            <input class="input" aria-label="Answer" placeholder="Answer" bind:value={answer.answer} />
            <button
              type="button"
              class="btn-danger"
              aria-label="Remove answer"
              onclick={() => draft && (draft.standard_answers = draft.standard_answers.filter((_, i) => i !== index))}>✕</button
            >
          </div>
        {/each}
        <button
          type="button"
          class="btn"
          data-testid="profile-add-answer"
          onclick={() => draft && (draft.standard_answers = [...draft.standard_answers, { question: '', answer: '' }])}>Add answer</button
        >
      </fieldset>

      <div class="flex items-center justify-end gap-2">
        {#if save.isSuccess}<span class="text-xs text-emerald-500" data-testid="profile-saved">Saved.</span>{/if}
        {#if save.error}<span class="text-red-500" role="alert">{save.error.message}</span>{/if}
        <button type="submit" class="btn-primary" data-testid="profile-save" disabled={save.isPending}>Save profile</button>
      </div>
    </form>
  {:else if profile.isError}
    <p class="text-red-500" role="alert">{profile.error.message}</p>
  {:else}
    <p class="font-mono text-zinc-500">loading…</p>
  {/if}
</section>
