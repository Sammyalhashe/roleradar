import { describe, expect, it } from 'vitest'
import { PhoneMedia } from './media.svelte'

function fakeQuery(matches: boolean) {
  let listener: (event: { matches: boolean }) => void = () => {}
  return {
    query: {
      matches,
      addEventListener: (_type: 'change', next: (event: { matches: boolean }) => void) => {
        listener = next
      },
    },
    change: (next: boolean) => listener({ matches: next }),
  }
}

describe('phone media', () => {
  it('starts from the current match and follows changes', () => {
    const { query, change } = fakeQuery(true)
    const media = new PhoneMedia(query)
    expect(media.isPhone).toBe(true)

    change(false)
    expect(media.isPhone).toBe(false)
  })
})
