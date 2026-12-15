import { BROWSER_PROFILES, FIXTURE_META, INITIAL_SESSION, REQUEST_FIXTURES, SESSION_SCENARIOS, makeHomeTab } from '../fixtures'
import type { BrowserAdapter, BrowserProfile, BrowserSettings, BrowserSnapshot, BrowserTab, DemoAuthState, NavigateResult, PendingRequest, RequestDecision, RequestKind, RequestResult, SessionState } from '../types'

const clone = <T>(value: T): T => structuredClone(value)

const normalizeInput = (value: string) => value.trim().toLowerCase().replace(/^(https?:\/\/)/, '').replace(/\/$/, '')
const fixtureFor = (address: string) => Object.prototype.hasOwnProperty.call(FIXTURE_META, address) ? FIXTURE_META[address] : undefined

const makeSnapshot = (profile: BrowserProfile, privateMode: boolean, strictProtection: boolean, popupNotice: string | null, notice: string | null, pendingRequest: PendingRequest | null, session: SessionState): BrowserSnapshot => ({
  profile: clone(profile),
  strictProtection,
  privateMode,
  popupNotice,
  notice,
  pendingRequest: pendingRequest ? clone(pendingRequest) : null,
  session: clone(session),
  transport: session.status === 'ready' ? 'simulated' : 'unavailable',
})

const resetPrivateProfile = (profile: BrowserProfile): BrowserProfile => ({
  ...clone(profile),
  tabs: [makeHomeTab(`${profile.id}-private-home`)],
  activeTabId: `${profile.id}-private-home`,
  history: [],
  bookmarks: [],
})

export class DemoBrowserAdapter implements BrowserAdapter {
  private profiles = clone(BROWSER_PROFILES)
  private privatePartitions = new Map<string, BrowserProfile>()
  private strictProtection = true
  private popupNotice: string | null = null
  private notice: string | null = null
  private pendingRequest: PendingRequest | null = null
  private session = clone(INITIAL_SESSION)
  private activeProfileId = 'owner'
  private requestSerial = 0
  private tabSerial = 0

  private nextTabId(profileId: string, privateMode: boolean) {
    this.tabSerial += 1
    return `${profileId}-${privateMode ? 'private-' : ''}tab-${this.tabSerial}`
  }

  private profileFor(profileId: string, privateMode: boolean): BrowserProfile {
    const normal = this.profiles.find((candidate) => candidate.id === profileId) ?? this.profiles[0]
    if (!privateMode) return normal
    const existing = this.privatePartitions.get(normal.id)
    if (existing) return existing
    const created = resetPrivateProfile(normal)
    this.privatePartitions.set(normal.id, created)
    return created
  }

  private prepareProfile(profileId: string) {
    if (this.activeProfileId !== profileId) {
      this.privatePartitions.clear()
      this.pendingRequest = null
      this.popupNotice = null
      this.notice = null
      this.activeProfileId = profileId
    }
  }

  private snapshot(profileId: string, privateMode = false) {
    this.prepareProfile(profileId)
    if (this.pendingRequest && (this.pendingRequest.profileId !== profileId || this.pendingRequest.privateMode !== privateMode)) {
      this.pendingRequest = null
      this.popupNotice = null
      this.notice = null
    }
    return makeSnapshot(this.profileFor(profileId, privateMode), privateMode, this.strictProtection, this.popupNotice, this.notice, this.pendingRequestFor(profileId, privateMode), this.session)
  }

  private pendingRequestFor(profileId: string, privateMode: boolean) {
    if (!this.pendingRequest) return null
    if (this.pendingRequest.profileId !== profileId || this.pendingRequest.privateMode !== privateMode) return null
    const profile = this.profileFor(profileId, privateMode)
    if (profile.activeTabId !== this.pendingRequest.sourceTabId) return null
    return this.pendingRequest
  }

  private expirePendingRequest(profileId: string, privateMode: boolean, sourceTabId?: string) {
    if (!this.pendingRequest) return
    if (this.pendingRequest.profileId !== profileId || this.pendingRequest.privateMode !== privateMode) return
    if (sourceTabId && this.pendingRequest.sourceTabId !== sourceTabId) return
    this.pendingRequest = null
    this.popupNotice = null
  }

  private currentTab(profile: BrowserProfile, tabId: string) {
    return profile.tabs.find((tab) => tab.id === tabId)
  }

  private clearMessages() {
    this.popupNotice = null
    this.notice = null
  }

  private applyEntry(tab: BrowserTab, entry: BrowserTab['historyStack'][number]) {
    tab.url = entry.url
    tab.title = entry.title
    tab.fixture = entry.fixture
  }

  private commitNavigation(profile: BrowserProfile, tab: BrowserTab, normalized: string, privateMode: boolean) {
    const fixture = fixtureFor(normalized)
    if (!fixture) return false
    const entry = { url: normalized, title: fixture.title, fixture: fixture.fixture }
    tab.historyStack = tab.historyStack.slice(0, tab.historyIndex + 1)
    tab.historyStack.push(entry)
    tab.historyIndex = tab.historyStack.length - 1
    this.applyEntry(tab, entry)
    if (!privateMode) profile.history = [normalized, ...profile.history.filter((item) => item !== normalized)].slice(0, 20)
    return true
  }

  async getSnapshot(profileId: string, privateMode = false): Promise<BrowserSnapshot> {
    return this.snapshot(profileId, privateMode)
  }

  async navigate(profileId: string, tabId: string, input: string, privateMode = false): Promise<NavigateResult> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    const tab = this.currentTab(profile, tabId)
    const normalized = normalizeInput(input)
    this.clearMessages()
    if (!tab || !normalized) {
      const reason = 'Enter one of the bundled local fixture addresses to continue.'
      this.notice = reason
      return { ok: false, reason, snapshot: this.snapshot(profileId, privateMode) }
    }

    const requestKind = Object.entries(REQUEST_FIXTURES).find(([, request]) => request.source === normalized)?.[0] as RequestKind | undefined
    if (requestKind) {
      const requested = this.openRequest(profileId, tabId, requestKind, privateMode)
      return { ok: false, reason: requested.ok === false ? requested.reason : requested.snapshot.notice ?? 'Request held for review.', snapshot: requested.snapshot }
    }

    if (!fixtureFor(normalized)) {
      const reason = 'Navigation held · this demo only opens local synthetic pages.'
      this.notice = reason
      return { ok: false, reason, snapshot: this.snapshot(profileId, privateMode) }
    }

    this.expirePendingRequest(profileId, privateMode, tabId)
    this.commitNavigation(profile, tab, normalized, privateMode)
    this.notice = `Opened ${normalized} · local fixture`
    return { ok: true, snapshot: this.snapshot(profileId, privateMode) }
  }

  async back(profileId: string, tabId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    const tab = this.currentTab(profile, tabId)
    this.clearMessages()
    if (!tab || tab.historyIndex <= 0) {
      this.notice = 'No earlier local page in this tab.'
      return this.snapshot(profileId, privateMode)
    }
    this.expirePendingRequest(profileId, privateMode, tabId)
    tab.historyIndex -= 1
    this.applyEntry(tab, tab.historyStack[tab.historyIndex])
    this.notice = 'Moved back in this tab history.'
    return this.snapshot(profileId, privateMode)
  }

  async forward(profileId: string, tabId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    const tab = this.currentTab(profile, tabId)
    this.clearMessages()
    if (!tab || tab.historyIndex >= tab.historyStack.length - 1) {
      this.notice = 'No later local page in this tab.'
      return this.snapshot(profileId, privateMode)
    }
    this.expirePendingRequest(profileId, privateMode, tabId)
    tab.historyIndex += 1
    this.applyEntry(tab, tab.historyStack[tab.historyIndex])
    this.notice = 'Moved forward in this tab history.'
    return this.snapshot(profileId, privateMode)
  }

  async goBack(profileId: string, tabId: string, privateMode = false) {
    return this.back(profileId, tabId, privateMode)
  }

  async goForward(profileId: string, tabId: string, privateMode = false) {
    return this.forward(profileId, tabId, privateMode)
  }

  async reload(profileId: string, tabId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    const tab = this.currentTab(profile, tabId)
    this.clearMessages()
    if (tab?.url) this.expirePendingRequest(profileId, privateMode, tabId)
    this.notice = tab?.url ? `Reloaded ${tab.url} · local fixture` : 'New tab is ready.'
    return this.snapshot(profileId, privateMode)
  }

  async newTab(profileId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    this.expirePendingRequest(profileId, privateMode)
    const id = this.nextTabId(profileId, privateMode)
    profile.tabs.push(makeHomeTab(id))
    profile.activeTabId = id
    this.notice = 'New local tab opened.'
    return this.snapshot(profileId, privateMode)
  }

  async closeTab(profileId: string, tabId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    const previousActiveTabId = profile.activeTabId
    const requestedIndex = profile.tabs.findIndex((tab) => tab.id === tabId)
    if (requestedIndex < 0) return this.snapshot(profileId, privateMode)
    if (profile.tabs.length === 1) {
      profile.tabs[0] = makeHomeTab(profile.tabs[0].id)
      profile.activeTabId = profile.tabs[0].id
    } else {
      profile.tabs = profile.tabs.filter((tab) => tab.id !== tabId)
      if (profile.activeTabId === tabId) profile.activeTabId = profile.tabs[Math.max(0, requestedIndex - 1)]?.id ?? profile.tabs[0].id
    }
    if (previousActiveTabId !== profile.activeTabId || this.pendingRequest?.sourceTabId === tabId) this.expirePendingRequest(profileId, privateMode)
    this.notice = 'Tab closed.'
    return this.snapshot(profileId, privateMode)
  }

  async selectTab(profileId: string, tabId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    if (profile.activeTabId !== tabId && profile.tabs.some((tab) => tab.id === tabId)) {
      this.expirePendingRequest(profileId, privateMode)
      profile.activeTabId = tabId
    }
    this.notice = 'Tab selected.'
    return this.snapshot(profileId, privateMode)
  }

  async toggleBookmark(profileId: string, url: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    if (privateMode) {
      this.notice = 'Bookmarks are unavailable in private browsing.'
      return this.snapshot(profileId, privateMode)
    }
    if (url) profile.bookmarks = profile.bookmarks.includes(url) ? profile.bookmarks.filter((item) => item !== url) : [url, ...profile.bookmarks]
    this.notice = profile.bookmarks.includes(url) ? 'Bookmark saved.' : 'Bookmark removed.'
    return this.snapshot(profileId, privateMode)
  }

  async clearHistory(profileId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    profile.history = []
    for (const tab of profile.tabs) {
      const currentEntry = { url: tab.url, title: tab.title, fixture: tab.fixture }
      tab.historyStack = [currentEntry]
      tab.historyIndex = 0
    }
    this.notice = privateMode ? 'Private history cleared.' : 'Normal history cleared.'
    return this.snapshot(profileId, privateMode)
  }

  async clearBookmarks(profileId: string, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    profile.bookmarks = []
    this.notice = privateMode ? 'Private bookmarks cleared.' : 'Saved pages cleared.'
    return this.snapshot(profileId, privateMode)
  }

  openRequest(profileId: string, tabId: string, kind: RequestKind, privateMode = false): RequestResult {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    const tab = this.currentTab(profile, tabId)
    const fixture = REQUEST_FIXTURES[kind]
    if (!tab) {
      const reason = 'This request is no longer attached to an open tab.'
      this.notice = reason
      return { ok: false, reason, snapshot: this.snapshot(profileId, privateMode) }
    }
    const request: PendingRequest = {
      id: `request-${++this.requestSerial}`,
      kind,
      sourceTabId: tab.id,
      profileId,
      sessionId: this.session.id,
      privateMode,
      target: fixture.target,
      message: fixture.message,
    }
    this.pendingRequest = request
    this.popupNotice = `${kind === 'popup' ? 'Popup' : 'Redirect'} blocked · choose an explicit local decision.`
    this.notice = this.popupNotice
    return { ok: false, reason: this.popupNotice, snapshot: this.snapshot(profileId, privateMode) }
  }

  requestPopup(profileId: string, tabId: string, privateMode = false) {
    return this.openRequest(profileId, tabId, 'popup', privateMode)
  }

  requestRedirect(profileId: string, tabId: string, privateMode = false) {
    return this.openRequest(profileId, tabId, 'redirect', privateMode)
  }

  resolveRequest(profileId: string, requestId: string, decision: RequestDecision, privateMode = false): RequestResult {
    this.prepareProfile(profileId)
    const request = this.pendingRequest
    const profile = this.profileFor(profileId, privateMode)
    if (!request || request.id !== requestId || request.profileId !== profileId || request.privateMode !== privateMode || request.sessionId !== this.session.id || profile.activeTabId !== request.sourceTabId || !this.currentTab(profile, request.sourceTabId)) {
      const reason = 'That request expired with its tab, profile, or session.'
      this.pendingRequest = null
      this.popupNotice = null
      this.notice = reason
      return { ok: false, reason, snapshot: this.snapshot(profileId, privateMode) }
    }
    this.pendingRequest = null
    this.popupNotice = null
    if (decision === 'deny') {
      this.notice = `${request.kind === 'popup' ? 'Popup' : 'Redirect'} denied · no external navigation occurred.`
      return { ok: true, snapshot: this.snapshot(profileId, privateMode) }
    }

    let targetTab = this.currentTab(profile, request.sourceTabId)
    if (request.kind === 'popup') {
      const newId = this.nextTabId(profileId, privateMode)
      targetTab = makeHomeTab(newId)
      profile.tabs.push(targetTab)
      profile.activeTabId = newId
    }
    if (!targetTab || !this.commitNavigation(profile, targetTab, request.target, privateMode)) {
      const reason = 'The approved request did not match a bundled fixture.'
      this.notice = reason
      return { ok: false, reason, snapshot: this.snapshot(profileId, privateMode) }
    }
    this.notice = `${request.kind === 'popup' ? 'Popup' : 'Redirect'} approved · opened ${request.target} locally.`
    return { ok: true, snapshot: this.snapshot(profileId, privateMode) }
  }

  approveRequest(profileId: string, requestId: string, privateMode = false) {
    return this.resolveRequest(profileId, requestId, 'approve', privateMode)
  }

  denyRequest(profileId: string, requestId: string, privateMode = false) {
    return this.resolveRequest(profileId, requestId, 'deny', privateMode)
  }

  async endPrivateSession(profileId: string): Promise<BrowserSnapshot> {
    this.privatePartitions.delete(profileId)
    if (this.pendingRequest?.profileId === profileId) this.pendingRequest = null
    this.clearMessages()
    this.notice = 'Private browsing ended. Its tabs, history, drafts, and requests were cleared.'
    return this.snapshot(profileId, false)
  }

  async setControl(profileId: string, key: keyof BrowserSettings, value: BrowserSettings[typeof key], privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, privateMode)
    this.clearMessages()
    profile.settings[key] = value as never
    const labels: Record<keyof BrowserSettings, string> = { keyboardOpen: 'Keyboard', muted: 'Audio', quality: 'Quality', viewport: 'Viewport', touch: 'Touch input' }
    this.notice = `${labels[key]} set to ${String(value)} · local simulation`
    return this.snapshot(profileId, privateMode)
  }

  async setSessionStatus(status: SessionState['status'], profileId = this.activeProfileId, privateMode = false): Promise<BrowserSnapshot> {
    if (this.session.status !== status) {
      this.pendingRequest = null
      this.popupNotice = null
    }
    this.session = { ...clone(SESSION_SCENARIOS[status]), id: this.session.id }
    if (status === 'expired') {
      this.privatePartitions.clear()
      this.pendingRequest = null
    }
    this.notice = this.session.detail
    return this.snapshot(profileId, privateMode && status !== 'expired')
  }

  async reconnectSession(profileId = this.activeProfileId, privateMode = false): Promise<BrowserSnapshot> {
    this.pendingRequest = null
    this.popupNotice = null
    this.session = { ...clone(SESSION_SCENARIOS.ready), id: this.session.id, reconnects: this.session.reconnects + 1 }
    this.notice = 'Reconnected to the local session fixture.'
    return this.snapshot(profileId, privateMode)
  }

  async setAuthState(profileId: string, authState: DemoAuthState, privateMode = false): Promise<BrowserSnapshot> {
    this.prepareProfile(profileId)
    const profile = this.profileFor(profileId, false)
    profile.authState = authState
    this.privatePartitions.delete(profileId)
    this.pendingRequest = null
    if (authState === 'signed-out' || authState === 'ended') this.session = { ...this.session, status: 'unavailable', label: authState === 'ended' ? 'Session ended' : 'Signed out', detail: 'Sign in is unavailable in this local demo.' }
    else this.session = { ...this.session, status: 'ready', label: 'Ready · simulated', detail: 'Local fixture transport only. No remote browser is connected.' }
    this.notice = authState === 'signed-out' ? 'Signed out of the demo profile. Private state was cleared.' : authState === 'locked' ? 'Session locked. Unlocking real authentication is unavailable.' : authState === 'ended' ? 'Remote session ended. No browser engine is connected.' : 'Demo profile unlocked.'
    return this.snapshot(profileId, privateMode && authState === 'signed-in')
  }

  async lockSession(profileId: string) {
    return this.setAuthState(profileId, 'locked')
  }

  async signOut(profileId: string) {
    return this.setAuthState(profileId, 'signed-out')
  }

  async endSession(profileId: string) {
    return this.setAuthState(profileId, 'ended')
  }

  setStrictProtection(value: boolean) {
    this.strictProtection = value
    this.popupNotice = null
    this.notice = value ? 'Strict local request blocking is on.' : 'Request policy is simulated and still cannot open external destinations.'
  }

  reset() {
    this.profiles = clone(BROWSER_PROFILES)
    this.privatePartitions.clear()
    this.strictProtection = true
    this.popupNotice = null
    this.notice = null
    this.pendingRequest = null
    this.session = clone(INITIAL_SESSION)
    this.activeProfileId = 'owner'
    this.requestSerial = 0
    this.tabSerial = 0
  }
}

export const demoBrowserAdapter = new DemoBrowserAdapter()
