import { describe, expect, it } from 'vitest'
import { applicationServerKey, pushStatus, type PushEnvironment } from './push'

const ready: PushEnvironment = {
  isIos: false,
  standalone: false,
  supported: true,
  permission: 'default',
  subscribed: false,
}

describe('pushStatus', () => {
  it('is off when supported but not yet subscribed', () => {
    expect(pushStatus(ready)).toBe('off')
  })

  it('is on only when permission is granted and a subscription exists', () => {
    expect(pushStatus({ ...ready, permission: 'granted', subscribed: true })).toBe('on')
    expect(pushStatus({ ...ready, permission: 'granted', subscribed: false })).toBe('off')
  })

  it('reports denied permission', () => {
    expect(pushStatus({ ...ready, permission: 'denied' })).toBe('denied')
  })

  it('asks iOS users to install first, because Safari tabs expose no push API', () => {
    expect(pushStatus({ ...ready, isIos: true, supported: false })).toBe('needs-install')
    expect(pushStatus({ ...ready, isIos: true, standalone: true })).toBe('off')
  })

  it('reports browsers without push support', () => {
    expect(pushStatus({ ...ready, supported: false })).toBe('unsupported')
  })
})

describe('applicationServerKey', () => {
  it('decodes unpadded base64url into bytes', () => {
    expect([...applicationServerKey('_-8')]).toEqual([0xff, 0xef])
  })
})
