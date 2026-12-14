interface PhoneQuery {
  matches: boolean
  addEventListener: (type: 'change', listener: (event: { matches: boolean }) => void) => void
}

export class PhoneMedia {
  isPhone = $state(false)

  constructor(query: PhoneQuery) {
    this.isPhone = query.matches
    query.addEventListener('change', (event) => (this.isPhone = event.matches))
  }
}

export const media = new PhoneMedia(matchMedia('(max-width: 767px)'))
