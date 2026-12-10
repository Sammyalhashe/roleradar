export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const result = [...items]
  if (from === to || from < 0 || from >= result.length || to < 0 || to >= result.length) return result
  const [moved] = result.splice(from, 1)
  result.splice(to, 0, moved as T)
  return result
}
