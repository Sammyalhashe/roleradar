import { browserStore } from './store'

const THEME_KEY = 'roleradar:theme'

function initialDark(): boolean {
  const stored = browserStore.getItem(THEME_KEY)
  if (stored) return stored === 'dark'
  return matchMedia('(prefers-color-scheme: dark)').matches
}

const THEME_COLORS = { light: '#fafafa', dark: '#09090b' }

function syncThemeColor(dark: boolean) {
  document
    .querySelector('meta[name="theme-color"]')
    ?.setAttribute('content', dark ? THEME_COLORS.dark : THEME_COLORS.light)
}

class Theme {
  dark = $state(initialDark())

  constructor() {
    syncThemeColor(this.dark)
  }

  toggle() {
    this.dark = !this.dark
    document.documentElement.classList.toggle('dark', this.dark)
    syncThemeColor(this.dark)
    browserStore.setItem(THEME_KEY, this.dark ? 'dark' : 'light')
  }
}

export const theme = new Theme()
