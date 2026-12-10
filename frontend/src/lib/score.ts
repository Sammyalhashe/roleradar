export interface ScoreStyle {
  badge: string
  label: 'strong' | 'good' | 'fair' | 'weak' | 'poor' | 'unranked'
}

const BANDS: { min: number; style: ScoreStyle }[] = [
  { min: 85, style: { label: 'strong', badge: 'bg-emerald-600 text-white' } },
  { min: 70, style: { label: 'good', badge: 'bg-lime-600 text-white' } },
  { min: 50, style: { label: 'fair', badge: 'bg-amber-500 text-black' } },
  { min: 30, style: { label: 'weak', badge: 'bg-orange-600 text-white' } },
  { min: 0, style: { label: 'poor', badge: 'bg-red-700 text-white' } },
]

const UNRANKED: ScoreStyle = {
  label: 'unranked',
  badge: 'bg-zinc-300 text-zinc-700 dark:bg-zinc-700 dark:text-zinc-300',
}

export function scoreStyle(score: number | null | undefined): ScoreStyle {
  if (score === null || score === undefined) return UNRANKED
  return (BANDS.find((band) => score >= band.min) ?? BANDS[BANDS.length - 1]!).style
}
