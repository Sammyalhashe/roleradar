import {
  loadActiveTab,
  loadTabFilters,
  saveActiveTab,
  saveTabFilters,
  type TabFilters,
} from './viewState'
import { backStack } from './history'
import { browserStore } from './store'

export type ModalName = 'provider' | 'upload' | 'watchlist' | 'resume-edit'

class UiState {
  activeResumeId = $state<number | null>(loadActiveTab(browserStore))
  private modal = $state<ModalName | null>(null)
  private jobId = $state<number | null>(null)
  private filtersByTab = $state<Record<number, TabFilters>>({})
  private releaseModal: (() => void) | null = null
  private releaseDrawer: (() => void) | null = null

  get openModal(): ModalName | null {
    return this.modal
  }

  get selectedJobId(): number | null {
    return this.jobId
  }

  set selectedJobId(id: number | null) {
    if (id !== null && this.jobId === null) {
      this.releaseDrawer = backStack.push(() => {
        this.jobId = null
        this.releaseDrawer = null
      })
    } else if (id === null) {
      this.releaseDrawer?.()
      this.releaseDrawer = null
    }
    this.jobId = id
  }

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
    if (this.modal === null) {
      this.releaseModal = backStack.push(() => {
        this.modal = null
        this.releaseModal = null
      })
    }
    this.modal = modal
  }

  closeModal() {
    this.releaseModal?.()
    this.releaseModal = null
    this.modal = null
  }
}

export const ui = new UiState()
