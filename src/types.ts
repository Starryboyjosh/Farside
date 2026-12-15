export type BrowserView = 'home' | 'page' | 'tabs' | 'history' | 'bookmarks' | 'settings'

export type FixtureId = 'home' | 'docs' | 'media' | 'status'

export type SessionStatus = 'connecting' | 'ready' | 'reconnecting' | 'paused' | 'expired' | 'capacity' | 'error' | 'unavailable'

export type DemoAuthState = 'signed-out' | 'signed-in' | 'locked' | 'ended'

export type RequestKind = 'popup' | 'redirect'

export type QualityPreset = 'auto' | 'low' | '480p' | '720p'

export type ViewportPreset = 'phone' | 'tablet' | 'desktop'

export type TouchSupport = 'simulated' | 'unavailable'

export interface TabHistoryEntry {
  url: string
  title: string
  fixture: FixtureId
}

export interface BrowserTab {
  id: string
  title: string
  url: string
  fixture: FixtureId
  historyStack: TabHistoryEntry[]
  historyIndex: number
}

export interface BrowserSettings {
  keyboardOpen: boolean
  muted: boolean
  quality: QualityPreset
  viewport: ViewportPreset
  touch: TouchSupport
}

export interface BrowserProfile {
  id: string
  name: string
  initials: string
  accent: 'violet' | 'slate' | 'blue'
  authState: DemoAuthState
  tabs: BrowserTab[]
  activeTabId: string
  history: string[]
  bookmarks: string[]
  settings: BrowserSettings
}

export interface SessionState {
  id: string
  status: SessionStatus
  label: string
  detail: string
  reconnects: number
}

export interface PendingRequest {
  id: string
  kind: RequestKind
  sourceTabId: string
  profileId: string
  sessionId: string
  privateMode: boolean
  target: string
  message: string
}

export interface BrowserSnapshot {
  profile: BrowserProfile
  strictProtection: boolean
  privateMode: boolean
  popupNotice: string | null
  notice: string | null
  pendingRequest: PendingRequest | null
  session: SessionState
  transport: 'simulated' | 'unavailable'
}

export type NavigateResult =
  | { ok: true; snapshot: BrowserSnapshot }
  | { ok: false; reason: string; snapshot: BrowserSnapshot }

export type RequestDecision = 'approve' | 'deny'

export type RequestResult =
  | { ok: true; snapshot: BrowserSnapshot }
  | { ok: false; reason: string; snapshot: BrowserSnapshot }

export interface BrowserAdapter {
  getSnapshot(profileId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  navigate(profileId: string, tabId: string, input: string, privateMode?: boolean): Promise<NavigateResult>
  back(profileId: string, tabId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  forward(profileId: string, tabId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  reload(profileId: string, tabId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  newTab(profileId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  closeTab(profileId: string, tabId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  selectTab(profileId: string, tabId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  toggleBookmark(profileId: string, url: string, privateMode?: boolean): Promise<BrowserSnapshot>
  clearHistory(profileId: string, privateMode?: boolean): Promise<BrowserSnapshot>
  clearBookmarks(profileId: string, privateMode?: boolean): Promise<BrowserSnapshot>
}
