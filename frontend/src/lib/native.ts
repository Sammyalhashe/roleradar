import { Capacitor } from '@capacitor/core'
import { api } from '../api/client'

const TOKEN_KEY = 'roleradar.nativePushToken'

export interface NativePushState {
  permission: NotificationPermission
  registered: boolean
}

export function isNativeApp(): boolean {
  return Capacitor.isNativePlatform()
}

async function pushPlugin() {
  return (await import('@capacitor/push-notifications')).PushNotifications
}

function toNotificationPermission(receive: string): NotificationPermission {
  return receive === 'granted' || receive === 'denied' ? receive : 'default'
}

export async function nativePushState(): Promise<NativePushState> {
  const { receive } = await (await pushPlugin()).checkPermissions()
  return { permission: toNotificationPermission(receive), registered: localStorage.getItem(TOKEN_KEY) !== null }
}

async function registerAndPostToken(): Promise<void> {
  const push = await pushPlugin()
  const handles: { remove: () => Promise<void> }[] = []
  try {
    const token = new Promise<string>((resolve, reject) => {
      void push.addListener('registration', ({ value }) => resolve(value)).then((h) => handles.push(h))
      void push.addListener('registrationError', ({ error }) => reject(new Error(error))).then((h) => handles.push(h))
    })
    await push.register()
    const value = await token
    await api.registerNativePushToken(value)
    localStorage.setItem(TOKEN_KEY, value)
  } finally {
    await Promise.all(handles.map((h) => h.remove()))
  }
}

export async function registerNativePush(): Promise<boolean> {
  const push = await pushPlugin()
  const { receive } = await push.checkPermissions()
  const granted = receive === 'granted' || (await push.requestPermissions()).receive === 'granted'
  if (!granted) return false
  await registerAndPostToken()
  return true
}

export async function unregisterNativePush(): Promise<void> {
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) await api.unregisterNativePushToken(token)
  await (await pushPlugin()).unregister()
  localStorage.removeItem(TOKEN_KEY)
}

function openSameOrigin(url: unknown): void {
  if (typeof url !== 'string') return
  const target = new URL(url, location.origin)
  if (target.origin === location.origin) location.assign(target.href)
}

export async function initNative(): Promise<void> {
  if (!isNativeApp()) return
  const [{ App }, push] = await Promise.all([import('@capacitor/app'), pushPlugin()])
  await App.addListener('backButton', ({ canGoBack }) => {
    if (canGoBack) history.back()
    else void App.exitApp()
  })
  await push.addListener('pushNotificationActionPerformed', ({ notification }) => openSameOrigin(notification.data?.url))
  const { receive } = await push.checkPermissions()
  if (receive === 'granted') await registerAndPostToken()
}
