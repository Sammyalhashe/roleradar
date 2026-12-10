import { describe, expect, it } from 'vitest'
import { moveItem } from './reorder'

describe('moveItem', () => {
  it('moves an item forward and backward', () => {
    expect(moveItem([1, 2, 3], 0, 2)).toEqual([2, 3, 1])
    expect(moveItem([1, 2, 3], 2, 1)).toEqual([1, 3, 2])
  })

  it('ignores out-of-range moves without mutating the input', () => {
    const input = [1, 2, 3]
    expect(moveItem(input, 0, 3)).toEqual([1, 2, 3])
    expect(moveItem(input, -1, 1)).toEqual([1, 2, 3])
    expect(input).toEqual([1, 2, 3])
  })
})
