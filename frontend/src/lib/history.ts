interface HistoryHost {
  history: Pick<History, 'pushState' | 'back'>
  addEventListener: (type: 'popstate', listener: () => void) => void
}

interface Layer {
  onPop: () => void
}

// Each open overlay owns one history entry, so the back gesture closes it
// instead of leaving the app.
export function createBackStack(host: HistoryHost) {
  const layers: Layer[] = []
  let ownBacks = 0

  host.addEventListener('popstate', () => {
    if (ownBacks > 0) {
      ownBacks--
      return
    }
    layers.pop()?.onPop()
  })

  return {
    push(onPop: () => void): () => void {
      const layer: Layer = { onPop }
      host.history.pushState(null, '')
      layers.push(layer)
      return () => {
        const index = layers.indexOf(layer)
        if (index === -1) return
        layers.splice(index, 1)
        ownBacks++
        host.history.back()
      }
    },
  }
}

export const backStack = createBackStack(window)
