import {
  loadActiveTab,
  loadTabFilters,
  saveActiveTab,
  saveTabFilters,
  type TabFilters,
} from './viewState'
import { browserStore } from './store'

export type ModalName = 'provider' | 'upload' | 'watchlist' | 'resume-edit'

class UiState {
  activeResumeId = $state<number | null>(loadActiveTab(browserStore))
  openModal = $state<ModalName | null>(null)
  selectedJobId = $state<number | null>(null)
  private filtersByTab = $state<Record<number, TabFilters>>({})

  selectTab(resumeId: number) {
    if (resumeId === this.activeResumeId) return
    this.activeResumeId = resumeId
    this.selectedJobId = null
    saveActiveTab(browserStore, resumeId)
  }

  filtersFor(resumeId: number): TabFilters {
    return this.filtersByTab[resumeId] ?? loadTabFilters(browserStore, resumeId)
  }

  patchFilters(resumeId: number, patch: Partial<TabFilters>) {
    const next = { ...this.filtersFor(resumeId), ...patch }
    this.filtersByTab[resumeId] = next
    saveTabFilters(browserStore, resumeId, next)
  }

  show(modal: ModalName) {
    this.openModal = modal
  }

  closeModal() {
    this.openModal = null
  }
}

export const ui = new UiState()
