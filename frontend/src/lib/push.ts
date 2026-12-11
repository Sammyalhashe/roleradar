export type PushStatus = 'needs-install' | 'unsupported' | 'denied' | 'off' | 'on'

export interface PushEnvironment {
  isIos: boolean
  standalone: boolean
  supported: boolean
  permission: NotificationPermission
  subscribed: boolean
}

export function pushStatus(env: PushEnvironment): PushStatus {
  if (env.isIos && !env.standalone) return 'needs-install'
  if (!env.supported) return 'unsupported'
  if (env.permission === 'denied') return 'denied'
  return env.permission === 'granted' && env.subscribed ? 'on' : 'off'
}

export function applicationServerKey(base64Url: string): Uint8Array<ArrayBuffer> {
  const base64 = base64Url.replace(/-/g, '+').replace(/_/g, '/')
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0))
}

export function isIos(): boolean {
  const iPadOs = navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1
  return /iPhone|iPad|iPod/.test(navigator.userAgent) || iPadOs
}

export function isStandalone(): boolean {
  const iosStandalone = (navigator as Navigator & { standalone?: boolean }).standalone === true
  return iosStandalone || matchMedia('(display-mode: standalone)').matches
}

export function pushSupported(): boolean {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
}
