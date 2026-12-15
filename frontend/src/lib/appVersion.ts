const ENTRY = /\/assets\/index-[\w-]+\.js/

export function entryScript(html: string): string | null {
  return html.match(ENTRY)?.[0] ?? null
}

export function runningEntry(): string | null {
  const script = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]')
  return entryScript(script?.getAttribute('src') ?? '')
}

export async function fetchServedIndex(): Promise<string> {
  const response = await fetch('/', { cache: 'no-store', credentials: 'same-origin' })
  return response.ok ? response.text() : ''
}

export async function newerBuildDeployed(
  running: string | null,
  fetchIndex: () => Promise<string> = fetchServedIndex,
): Promise<boolean> {
  if (!running) return false
  try {
    const served = entryScript(await fetchIndex())
    return served !== null && served !== running
  } catch {
    return false
  }
}
