import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { initNative, isNativeApp, registerNativePush } from './native'

const mocks = vi.hoisted(() => ({
  native: false,
  listeners: {} as Record<string, (event: unknown) => void>,
  permission: 'prompt',
  postedTokens: [] as string[],
  exitApp: vi.fn(),
  register: vi.fn(),
  requestPermissions: vi.fn(),
}))

vi.mock('@capacitor/core', () => ({ Capacitor: { isNativePlatform: () => mocks.native } }))
vi.mock('@capacitor/app', () => ({
  App: {
    addListener: async (name: string, callback: (event: unknown) => void) => {
      mocks.listeners[name] = callback
      return { remove: async () => {} }
    },
    exitApp: mocks.exitApp,
  },
}))
vi.mock('@capacitor/push-notifications', () => ({
  PushNotifications: {
    checkPermissions: async () => ({ receive: mocks.permission }),
    requestPermissions: mocks.requestPermissions,
    register: mocks.register,
    addListener: async (name: string, callback: (event: unknown) => void) => {
      mocks.listeners[name] = callback
      return { remove: async () => {} }
    },
  },
}))
vi.mock('../api/client', () => ({
  api: { registerNativePushToken: async (token: string) => void mocks.postedTokens.push(token) },
}))

beforeEach(() => {
  mocks.native = true
  mocks.permission = 'prompt'
  mocks.listeners = {}
  mocks.postedTokens = []
  mocks.exitApp.mockReset()
  mocks.requestPermissions.mockReset().mockImplementation(async () => ({ receive: 'granted' }))
  mocks.register.mockReset().mockImplementation(async () => mocks.listeners.registration?.({ value: 'fcm-token' }))
  localStorage.clear()
})
afterEach(() => vi.unstubAllGlobals())

describe('isNativeApp', () => {
  it('reflects the Capacitor platform', () => {
    expect(isNativeApp()).toBe(true)
    mocks.native = false
    expect(isNativeApp()).toBe(false)
  })
})

describe('initNative', () => {
  it('does nothing on the web', async () => {
    mocks.native = false

    await initNative()

    expect(mocks.listeners).toEqual({})
  })

  it('maps the Android back button to history back and exits when there is nowhere to go', async () => {
    const back = vi.spyOn(history, 'back').mockImplementation(() => {})
    await initNative()

    mocks.listeners.backButton!({ canGoBack: true })
    expect(back).toHaveBeenCalledOnce()
    expect(mocks.exitApp).not.toHaveBeenCalled()

    mocks.listeners.backButton!({ canGoBack: false })
    expect(mocks.exitApp).toHaveBeenCalledOnce()
  })

  it('opens the url carried by a tapped notification, same origin only', async () => {
    const assign = vi.fn()
    vi.stubGlobal('location', { origin: 'https://rr.example', assign })
    await initNative()
    const tap = (url: unknown) => mocks.listeners.pushNotificationActionPerformed!({ notification: { data: { url } } })

    tap('/jobs/3')
    tap('https://evil.example/')
    tap(undefined)

    expect(assign.mock.calls).toEqual([['https://rr.example/jobs/3']])
  })

  it('refreshes the token on start only when permission was already granted', async () => {
    await initNative()
    expect(mocks.register).not.toHaveBeenCalled()

    mocks.permission = 'granted'
    await initNative()
    expect(mocks.requestPermissions).not.toHaveBeenCalled()
    expect(mocks.postedTokens).toEqual(['fcm-token'])
  })
})

describe('registerNativePush', () => {
  it('asks for permission, registers and posts the token', async () => {
    expect(await registerNativePush()).toBe(true)

    expect(mocks.requestPermissions).toHaveBeenCalledOnce()
    expect(mocks.postedTokens).toEqual(['fcm-token'])
  })

  it('stops without registering when permission is denied', async () => {
    mocks.requestPermissions.mockImplementation(async () => ({ receive: 'denied' }))

    expect(await registerNativePush()).toBe(false)
    expect(mocks.register).not.toHaveBeenCalled()
  })
})
