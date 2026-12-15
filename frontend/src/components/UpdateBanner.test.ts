import { render, screen } from '@testing-library/svelte'
import { afterEach, describe, expect, it, vi } from 'vitest'
import UpdateBanner from './UpdateBanner.svelte'

function becomeVisible() {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
  document.dispatchEvent(new Event('visibilitychange'))
}

describe('update banner', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('offers a reload when the app returns to the foreground after a deploy', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('<script type="module" src="/assets/index-new222.js"></script>')),
    )
    render(UpdateBanner, { running: '/assets/index-old111.js' })
    expect(screen.queryByTestId('update-banner')).toBeNull()

    becomeVisible()

    expect(await screen.findByTestId('update-banner')).toHaveTextContent('New version available')
  })
})
