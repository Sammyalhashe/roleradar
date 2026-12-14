import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('theme color meta', () => {
  beforeEach(() => {
    vi.resetModules()
    localStorage.clear()
    document.head.innerHTML = '<meta name="theme-color" content="#09090b" />'
  })

  const themeColor = () => document.querySelector('meta[name="theme-color"]')?.getAttribute('content')

  it('follows the active theme', async () => {
    localStorage.setItem('roleradar:theme', 'light')
    const { theme } = await import('./theme.svelte')
    expect(themeColor()).toBe('#fafafa')

    theme.toggle()
    expect(themeColor()).toBe('#09090b')
  })
})
