import { browserStore } from './store'

const THEME_KEY = 'roleradar:theme'

function initialDark(): boolean {
  const stored = browserStore.getItem(THEME_KEY)
  if (stored) return stored === 'dark'
  return matchMedia('(prefers-color-scheme: dark)').matches
}

class Theme {
  dark = $state(initialDark())

  toggle() {
    this.dark = !this.dark
    document.documentElement.classList.toggle('dark', this.dark)
    browserStore.setItem(THEME_KEY, this.dark ? 'dark' : 'light')
  }
}

export const theme = new Theme()
