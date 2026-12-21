import { render, screen, waitFor } from '@testing-library/svelte'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App.svelte'
import { ui } from '../lib/ui.svelte'

const mocks = vi.hoisted(() => ({
  native: false,
  permission: 'prompt',
  registrationCallback: undefined as undefined | ((event: { value: string }) => void),
  requestPermissions: vi.fn(),
  unregister: vi.fn(),
}))

vi.mock('@capacitor/core', () => ({ Capacitor: { isNativePlatform: () => mocks.native } }))
vi.mock('@capacitor/app', () => ({ App: { addListener: async () => ({ remove: async () => {} }), exitApp: () => {} } }))
vi.mock('@capacitor/push-notifications', () => ({
  PushNotifications: {
    checkPermissions: async () => ({ receive: mocks.permission }),
    requestPermissions: mocks.requestPermissions,
    unregister: mocks.unregister,
    register: async () => mocks.registrationCallback?.({ value: 'fcm-token' }),
    addListener: async (name: string, callback: (event: { value: string }) => void) => {
      if (name === 'registration') mocks.registrationCallback = callback
      return { remove: async () => {} }
    },
  },
}))

type Call = { method: string; url: string; body: unknown }
let calls: Call[]

beforeEach(() => {
  calls = []
  localStorage.clear()
  mocks.native = false
  mocks.permission = 'prompt'
  mocks.requestPermissions.mockReset().mockImplementation(async () => {
    mocks.permission = 'granted'
    return { receive: 'granted' }
  })
  mocks.unregister.mockReset()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET'
      if (url.startsWith('/api/push/')) {
        calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null })
        return new Response(null, { status: 204 })
      }
      const routes: Record<string, unknown> = {
        '/api/providers': [],
        '/api/providers/types': [],
        '/api/settings': { comp_baseline: 250000 },
        '/api/status': { ai_configured: true, active_provider: null, resume_count: 0, job_count: 0, company_count: 0, current_sync: null },
        '/api/resumes': [],
        '/api/sync/latest': null,
        '/api/companies': [],
      }
      return url in routes ? new Response(JSON.stringify(routes[url])) : new Response('{}', { status: 404 })
    }),
  )
})
afterEach(() => {
  ui.closeModal()
  vi.unstubAllGlobals()
})

async function openSettings() {
  render(App)
  ui.show('provider')
  return screen.findByTestId('notification-settings')
}

describe('notification settings in the native app', () => {
  beforeEach(() => (mocks.native = true))

  it('enables through native push and posts the device token', async () => {
    await openSettings()
    expect(await screen.findByTestId('notification-status')).toHaveTextContent('Off for this device.')

    await userEvent.click(screen.getByRole('button', { name: 'Enable on this device' }))

    await waitFor(() => expect(screen.getByTestId('notification-status')).toHaveTextContent('On for this device.'))
    expect(calls).toEqual([{ method: 'POST', url: '/api/push/native-tokens', body: { token: 'fcm-token', platform: 'android' } }])
    expect(localStorage.length).toBeGreaterThan(0)
  })

  it('disables by deleting the stored token', async () => {
    mocks.permission = 'granted'
    await openSettings()
    await userEvent.click(await screen.findByRole('button', { name: 'Enable on this device' }))
    await screen.findByRole('button', { name: 'Disable' })
    calls.length = 0

    await userEvent.click(screen.getByRole('button', { name: 'Disable' }))

    await waitFor(() => expect(calls).toEqual([{ method: 'DELETE', url: '/api/push/native-tokens', body: { token: 'fcm-token' } }]))
    expect(mocks.unregister).toHaveBeenCalledOnce()
    await waitFor(() => expect(screen.getByTestId('notification-status')).toHaveTextContent('Off for this device.'))
  })

  it('reports blocked notifications when the system permission is denied', async () => {
    mocks.permission = 'denied'
    await openSettings()

    await waitFor(() => expect(screen.getByTestId('notification-status')).toHaveTextContent(/blocked/i))
  })
})

describe('notification settings on the web', () => {
  it('keeps the Web Push flow and never touches native push', async () => {
    await openSettings()

    expect(await screen.findByTestId('notification-status')).toHaveTextContent('This browser does not support push notifications.')
    expect(mocks.requestPermissions).not.toHaveBeenCalled()
    expect(calls).toEqual([])
  })
})
