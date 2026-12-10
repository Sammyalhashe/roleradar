import { describe, expect, it } from 'vitest'
import { scoreStyle } from './score'

describe('scoreStyle', () => {
  it.each([
    [100, 'strong'],
    [85, 'strong'],
    [84, 'good'],
    [70, 'good'],
    [69, 'fair'],
    [50, 'fair'],
    [49, 'weak'],
    [30, 'weak'],
    [29, 'poor'],
    [0, 'poor'],
  ])('maps %i to %s', (score, label) => {
    expect(scoreStyle(score).label).toBe(label)
  })

  it('treats a missing ranking as unranked', () => {
    expect(scoreStyle(null).label).toBe('unranked')
    expect(scoreStyle(undefined).label).toBe('unranked')
  })
})
