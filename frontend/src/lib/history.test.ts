import { describe, expect, it, vi } from 'vitest'
import { createBackStack } from './history'

function fakeHost() {
  let popstate: () => void = () => {}
  return {
    host: {
      history: { pushState: vi.fn(), back: vi.fn() },
      addEventListener: (_type: 'popstate', listener: () => void) => {
        popstate = listener
      },
    },
    pop: () => popstate(),
  }
}

describe('back stack', () => {
  it('pushes one history entry per layer and closes the top layer on popstate', () => {
    const { host, pop } = fakeHost()
    const stack = createBackStack(host)
    const onPop = vi.fn()
    stack.push(onPop)
    expect(host.history.pushState).toHaveBeenCalledTimes(1)

    pop()
    expect(onPop).toHaveBeenCalledTimes(1)
  })

  it('only closes the most recent layer per popstate', () => {
    const { host, pop } = fakeHost()
    const stack = createBackStack(host)
    const drawer = vi.fn()
    const modal = vi.fn()
    stack.push(drawer)
    stack.push(modal)

    pop()
    expect(modal).toHaveBeenCalledTimes(1)
    expect(drawer).not.toHaveBeenCalled()
  })

  it('goes back exactly once when closed by the app and ignores the resulting popstate', () => {
    const { host, pop } = fakeHost()
    const stack = createBackStack(host)
    const onPop = vi.fn()
    const release = stack.push(onPop)

    release()
    expect(host.history.back).toHaveBeenCalledTimes(1)
    pop()
    expect(onPop).not.toHaveBeenCalled()

    release()
    expect(host.history.back).toHaveBeenCalledTimes(1)
  })

  it('does not go back when the layer was already closed by popstate', () => {
    const { host, pop } = fakeHost()
    const stack = createBackStack(host)
    const release = stack.push(vi.fn())

    pop()
    release()
    expect(host.history.back).not.toHaveBeenCalled()
  })

  it('ignores popstate when no layer is open', () => {
    const { host, pop } = fakeHost()
    createBackStack(host)
    expect(() => pop()).not.toThrow()
  })
})
