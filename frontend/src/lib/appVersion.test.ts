import { describe, expect, it } from 'vitest'
import { entryScript, newerBuildDeployed } from './appVersion'

const page = (entry: string) => `<html><head><script type="module" crossorigin src="${entry}"></script></head></html>`

describe('app version', () => {
  it('finds the hashed entry script in served html', () => {
    expect(entryScript(page('/assets/index-B06lKmcg.js'))).toBe('/assets/index-B06lKmcg.js')
    expect(entryScript('<html>Sign in with Cloudflare Access</html>')).toBeNull()
  })

  it('reports a newer build only when the served entry differs from the running one', async () => {
    const running = '/assets/index-old111.js'
    expect(await newerBuildDeployed(running, async () => page('/assets/index-new222.js'))).toBe(true)
    expect(await newerBuildDeployed(running, async () => page(running))).toBe(false)
  })

  it('stays quiet in dev, on login pages and on network errors', async () => {
    expect(await newerBuildDeployed(null, async () => page('/assets/index-new222.js'))).toBe(false)
    expect(await newerBuildDeployed('/assets/index-old111.js', async () => '<html>login</html>')).toBe(false)
    expect(
      await newerBuildDeployed('/assets/index-old111.js', async () => {
        throw new TypeError('Failed to fetch')
      }),
    ).toBe(false)
  })
})
