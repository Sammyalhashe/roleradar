<script lang="ts">
  import { createMutation } from '@tanstack/svelte-query'
  import { onMount } from 'svelte'
  import { api } from '../api/client'
  import {
    applicationServerKey,
    isIos,
    isStandalone,
    pushStatus,
    pushSupported,
    type PushEnvironment,
  } from '../lib/push'
  import { isNativeApp, nativePushState, registerNativePush, unregisterNativePush } from '../lib/native'

  const native = isNativeApp()
  const supported = native || pushSupported()
  let permission = $state<PushEnvironment['permission']>(supported && !native ? Notification.permission : 'default')
  let subscribed = $state(false)
  let testResult = $state<string | null>(null)

  const status = $derived(
    pushStatus({ isIos: isIos(), standalone: isStandalone(), supported, permission, subscribed } satisfies PushEnvironment),
  )

  async function currentSubscription(): Promise<PushSubscription | null> {
    if (!supported) return null
    const registration = await navigator.serviceWorker.ready
    return registration.pushManager.getSubscription()
  }

  async function refresh(): Promise<void> {
    if (native) {
      const state = await nativePushState()
      permission = state.permission
      subscribed = state.registered
      return
    }
    if (supported) permission = Notification.permission
    subscribed = (await currentSubscription()) !== null
  }

  onMount(() => void refresh())

  const enable = createMutation(() => ({
    mutationFn: async () => {
      if (native) {
        await registerNativePush()
        return
      }
      if ((await Notification.requestPermission()) !== 'granted') return
      const { public_key } = await api.pushKey()
      const registration = await navigator.serviceWorker.ready
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: applicationServerKey(public_key),
      })
      const { endpoint, keys } = subscription.toJSON()
      if (!endpoint || !keys?.p256dh || !keys.auth) throw new Error('The browser returned an incomplete push subscription')
      await api.subscribePush({ endpoint, keys: { p256dh: keys.p256dh, auth: keys.auth } })
    },
    onSettled: refresh,
  }))

  const disable = createMutation(() => ({
    mutationFn: async () => {
      if (native) {
        await unregisterNativePush()
        return
      }
      const subscription = await currentSubscription()
      if (!subscription) return
      await api.unsubscribePush(subscription.endpoint)
      await subscription.unsubscribe()
    },
    onSettled: refresh,
  }))

  const sendTest = createMutation(() => ({
    mutationFn: api.testPush,
    onMutate: () => (testResult = null),
    onSuccess: ({ sent }) => (testResult = sent ? `Sent to ${sent} device(s).` : 'No device received it.'),
  }))

  const error = $derived(enable.error ?? disable.error ?? sendTest.error)
</script>

<section data-testid="notification-settings">
  <h3 class="mb-2 font-mono text-sm font-semibold">Notifications</h3>
  {#if status === 'needs-install'}
    <p class="text-zinc-500" data-testid="notification-status">
      Add RoleRadar to your Home Screen first (Share, then Add to Home Screen), then open it from there to enable notifications.
    </p>
  {:else if status === 'unsupported'}
    <p class="text-zinc-500" data-testid="notification-status">This browser does not support push notifications.</p>
  {:else if status === 'denied'}
    <p class="text-zinc-500" data-testid="notification-status">
      Notifications are blocked for this site. Allow them in your browser or system settings, then reload.
    </p>
  {:else}
    <div class="flex flex-wrap items-center gap-2">
      <span class="text-zinc-500" data-testid="notification-status">{status === 'on' ? 'On for this device.' : 'Off for this device.'}</span>
      {#if status === 'on'}
        <button class="btn" disabled={sendTest.isPending} onclick={() => sendTest.mutate()}>Send test</button>
        <button class="btn" disabled={disable.isPending} onclick={() => disable.mutate()}>Disable</button>
      {:else}
        <button class="btn-primary" disabled={enable.isPending} onclick={() => enable.mutate()}>Enable on this device</button>
      {/if}
    </div>
    {#if testResult}<p class="mt-1 text-xs text-emerald-500">{testResult}</p>{/if}
    {#if error}<p class="mt-1 text-red-500" role="alert">{error.message}</p>{/if}
  {/if}
</section>
