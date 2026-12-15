import { describe, expect, it } from 'vitest'
import { DemoBrowserAdapter } from './browserAdapter'

describe('DemoBrowserAdapter', () => {
  it('keeps fixture navigation local and deterministic', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    const result = await adapter.navigate('owner', tab.id, 'docs.farside.test')

    expect(result.ok).toBe(true)
    expect(result.snapshot.profile.tabs[0]?.url).toBe('docs.farside.test')
    expect(result.snapshot.transport).toBe('simulated')
    expect(result.snapshot.session.detail).toContain('No remote browser')
  })

  it('blocks an unsolicited popup in strict mode', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const result = await adapter.navigate('owner', initial.profile.tabs[0].id, 'popup.farside.test')

    expect(result.ok).toBe(false)
    expect(result.snapshot.popupNotice).toContain('Popup blocked')
  })

  it('keeps profile state isolated in the in-memory adapter', async () => {
    const adapter = new DemoBrowserAdapter()
    const owner = await adapter.getSnapshot('owner')
    const ownerTab = owner.profile.tabs[0]
    expect(ownerTab).toBeDefined()

    await adapter.navigate('owner', ownerTab.id, 'docs.farside.test')
    const family = await adapter.getSnapshot('family')

    expect(family.profile.tabs[0]?.url).toBe('')
    expect(family.profile.history).not.toContain('docs.farside.test')
  })

  it('does not write private visits into normal history', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner', true)
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    const privateResult = await adapter.navigate('owner', tab.id, 'media.farside.test', true)
    expect(privateResult.ok).toBe(true)

    const normal = await adapter.getSnapshot('owner')
    expect(normal.profile.history).not.toContain('media.farside.test')
    expect(privateResult.snapshot.privateMode).toBe(true)
  })

  it('keeps tab creation, selection, and close deterministic', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const firstTab = initial.profile.tabs[0]
    expect(firstTab).toBeDefined()

    const withNewTab = await adapter.newTab('owner')
    expect(withNewTab.profile.tabs).toHaveLength(initial.profile.tabs.length + 1)
    expect(withNewTab.profile.activeTabId).not.toBe(firstTab.id)

    const selected = await adapter.selectTab('owner', firstTab.id)
    expect(selected.profile.activeTabId).toBe(firstTab.id)
    const closed = await adapter.closeTab('owner', firstTab.id)
    expect(closed.profile.tabs).toHaveLength(initial.profile.tabs.length)
  })

  it('keeps tab ids unique after closing a middle tab and creating another', async () => {
    const adapter = new DemoBrowserAdapter()
    const first = await adapter.newTab('owner')
    const second = await adapter.newTab('owner')
    const middleTab = first.profile.tabs[first.profile.tabs.length - 1]
    expect(middleTab).toBeDefined()

    await adapter.closeTab('owner', middleTab.id)
    const created = await adapter.newTab('owner')
    const ids = created.profile.tabs.map((tab) => tab.id)

    expect(new Set(ids).size).toBe(ids.length)
    expect(created.profile.tabs.length).toBe(second.profile.tabs.length)
  })

  it('toggles bookmarks and clears only the selected profile history', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const url = 'docs.farside.test'
    const hadBookmark = initial.profile.bookmarks.includes(url)

    const toggled = await adapter.toggleBookmark('owner', url)
    expect(toggled.profile.bookmarks.includes(url)).toBe(!hadBookmark)
    const restored = await adapter.toggleBookmark('owner', url)
    expect(restored.profile.bookmarks.includes(url)).toBe(hadBookmark)

    const familyBefore = await adapter.getSnapshot('family')
    const cleared = await adapter.clearHistory('owner')
    const familyAfter = await adapter.getSnapshot('family')
    expect(cleared.profile.history).toEqual([])
    expect(familyAfter.profile.history).toEqual(familyBefore.profile.history)
  })

  it('removes recoverable per-tab entries when clearing history', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    await adapter.navigate('owner', tab.id, 'docs.farside.test')
    await adapter.navigate('owner', tab.id, 'media.farside.test')
    const cleared = await adapter.clearHistory('owner')
    const activeTab = cleared.profile.tabs.find((candidate) => candidate.id === tab.id)
    expect(activeTab).toBeDefined()
    expect(activeTab?.historyStack).toHaveLength(1)
    expect(activeTab?.historyStack[0]?.url).toBe('media.farside.test')
    expect(activeTab?.historyIndex).toBe(0)

    const back = await adapter.back('owner', tab.id)
    expect(back.profile.tabs.find((candidate) => candidate.id === tab.id)?.url).toBe('media.farside.test')
    expect(back.notice).toContain('No earlier')
  })

  it('rejects unknown and empty destinations without changing the active page', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    const unknown = await adapter.navigate('owner', tab.id, 'https://example.com/private')
    expect(unknown.ok).toBe(false)
    expect(unknown.snapshot.profile.tabs[0]?.url).toBe('')

    const empty = await adapter.navigate('owner', tab.id, '   ')
    expect(empty.ok).toBe(false)
    expect(empty.snapshot.profile.tabs[0]?.url).toBe('')
  })

  it.each(['__proto__', 'constructor', 'toString'])('rejects inherited fixture input %s without mutating history', async (input) => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()
    const historyBefore = [...initial.profile.history]

    const result = await adapter.navigate('owner', tab.id, input)

    expect(result.ok).toBe(false)
    expect(result.snapshot.profile.history).toEqual(historyBefore)
    expect(result.snapshot.profile.tabs.find((candidate) => candidate.id === tab.id)?.url).toBe('')
    expect(result.snapshot.pendingRequest).toBeNull()
  })

  it('returns snapshots that callers cannot mutate behind the adapter', async () => {
    const adapter = new DemoBrowserAdapter()
    const first = await adapter.getSnapshot('owner')
    first.profile.history.length = 0
    first.profile.tabs[0].title = 'caller mutation'

    const second = await adapter.getSnapshot('owner')
    expect(second.profile.history.length).toBeGreaterThan(0)
    expect(second.profile.tabs[0].title).not.toBe('caller mutation')
  })

  it('moves through per-tab history without touching the normal history index', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    await adapter.navigate('owner', tab.id, 'docs.farside.test')
    await adapter.navigate('owner', tab.id, 'media.farside.test')
    const back = await adapter.back('owner', tab.id)
    expect(back.profile.tabs[0]?.url).toBe('docs.farside.test')
    const forward = await adapter.goForward('owner', tab.id)
    expect(forward.profile.tabs[0]?.url).toBe('media.farside.test')
    const reloaded = await adapter.reload('owner', tab.id)
    expect(reloaded.profile.tabs[0]?.url).toBe('media.farside.test')
    expect(reloaded.notice).toContain('Reloaded')
  })

  it('keeps popup and redirect decisions local, explicit, and single-use', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    const popup = adapter.requestPopup('owner', tab.id)
    expect(popup.ok).toBe(false)
    expect(popup.snapshot.pendingRequest?.kind).toBe('popup')
    const approvedPopup = adapter.approveRequest('owner', popup.snapshot.pendingRequest!.id)
    expect(approvedPopup.ok).toBe(true)
    expect(approvedPopup.snapshot.profile.tabs).toHaveLength(2)
    expect(approvedPopup.snapshot.profile.tabs.find((candidate) => candidate.id === approvedPopup.snapshot.profile.activeTabId)?.url).toBe('docs.farside.test')

    const reused = adapter.approveRequest('owner', popup.snapshot.pendingRequest!.id)
    expect(reused.ok).toBe(false)
    if (reused.ok) throw new Error('a consumed request must not be approved twice')
    expect(reused.reason).toContain('expired')

    const activeTab = approvedPopup.snapshot.profile.activeTabId
    const redirect = adapter.requestRedirect('owner', activeTab)
    expect(redirect.ok).toBe(false)
    expect(redirect.snapshot.pendingRequest?.kind).toBe('redirect')
    const deniedRedirect = adapter.denyRequest('owner', redirect.snapshot.pendingRequest!.id)
    expect(deniedRedirect.ok).toBe(true)
    expect(deniedRedirect.snapshot.profile.tabs.find((candidate) => candidate.id === activeTab)?.url).toBe('docs.farside.test')
  })

  it('expires a popup when a new active tab replaces its source without mutating the new tab', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const sourceTab = initial.profile.tabs[0]
    expect(sourceTab).toBeDefined()

    const pending = adapter.requestPopup('owner', sourceTab.id)
    const withNewTab = await adapter.newTab('owner')
    const beforeApproval = await adapter.getSnapshot('owner')
    const stale = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)

    expect(withNewTab.profile.activeTabId).not.toBe(sourceTab.id)
    expect(stale.ok).toBe(false)
    if (stale.ok) throw new Error('a new active tab must expire the source request')
    expect(stale.reason).toContain('expired')
    expect(stale.snapshot.profile.tabs).toEqual(beforeApproval.profile.tabs)
    expect(stale.snapshot.profile.history).toEqual(beforeApproval.profile.history)
    expect(stale.snapshot.pendingRequest).toBeNull()
  })

  it('expires a redirect when the active tab changes before approval', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const sourceTab = initial.profile.tabs[0]
    expect(sourceTab).toBeDefined()
    const withNewTab = await adapter.newTab('owner')
    const secondTab = withNewTab.profile.tabs.find((tab) => tab.id !== sourceTab.id)
    expect(secondTab).toBeDefined()
    await adapter.selectTab('owner', sourceTab.id)

    const pending = adapter.requestRedirect('owner', sourceTab.id)
    const switched = await adapter.selectTab('owner', secondTab!.id)
    const stale = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)

    expect(switched.profile.activeTabId).toBe(secondTab!.id)
    expect(stale.ok).toBe(false)
    if (stale.ok) throw new Error('switching the active tab must expire the source request')
    expect(stale.reason).toContain('expired')
    expect(stale.snapshot.profile.tabs).toEqual(switched.profile.tabs)
    expect(stale.snapshot.profile.history).toEqual(switched.profile.history)
    expect(stale.snapshot.profile.tabs.find((tab) => tab.id === sourceTab.id)?.url).toBe('')
    expect(stale.snapshot.pendingRequest).toBeNull()
  })

  it('expires a redirect when switching browsing partitions', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const sourceTab = initial.profile.tabs[0]
    expect(sourceTab).toBeDefined()

    const pending = adapter.requestRedirect('owner', sourceTab.id)
    expect(pending.snapshot.pendingRequest?.kind).toBe('redirect')
    const privateSnapshot = await adapter.getSnapshot('owner', true)
    expect(privateSnapshot.pendingRequest).toBeNull()
    const normalSnapshot = await adapter.getSnapshot('owner')
    const stale = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)

    expect(normalSnapshot.pendingRequest).toBeNull()
    expect(stale.ok).toBe(false)
    if (stale.ok) throw new Error('a partition change must expire the source request')
    expect(stale.reason).toContain('expired')
    expect(stale.snapshot.profile.tabs.find((tab) => tab.id === sourceTab.id)?.url).toBe('')
    expect(stale.snapshot.pendingRequest).toBeNull()
  })

  it('expires a popup when its source document navigates before approval', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const sourceTab = initial.profile.tabs[0]
    expect(sourceTab).toBeDefined()

    const pending = adapter.requestPopup('owner', sourceTab.id)
    const navigated = await adapter.navigate('owner', sourceTab.id, 'docs.farside.test')
    const stale = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)

    expect(navigated.ok).toBe(true)
    expect(navigated.snapshot.pendingRequest).toBeNull()
    expect(stale.ok).toBe(false)
    if (stale.ok) throw new Error('source navigation must expire the pending request')
    expect(stale.reason).toContain('expired')
    expect(stale.snapshot.profile.tabs).toEqual(navigated.snapshot.profile.tabs)
    expect(stale.snapshot.profile.history).toEqual(navigated.snapshot.profile.history)
    expect(stale.snapshot.profile.tabs.find((tab) => tab.id === sourceTab.id)?.url).toBe('docs.farside.test')
    expect(stale.snapshot.pendingRequest).toBeNull()
  })

  it('rejects a stale approval attempted after session expiry without applying the request', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const sourceTab = initial.profile.tabs[0]
    expect(sourceTab).toBeDefined()

    const pending = adapter.requestRedirect('owner', sourceTab.id)
    const expired = await adapter.setSessionStatus('expired', 'owner')
    const stale = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)

    expect(expired.session.status).toBe('expired')
    expect(stale.ok).toBe(false)
    if (stale.ok) throw new Error('an expired session must reject an old approval')
    expect(stale.reason).toContain('expired')
    expect(stale.snapshot.session.status).toBe('expired')
    expect(stale.snapshot.profile.tabs).toEqual(expired.profile.tabs)
    expect(stale.snapshot.profile.history).toEqual(expired.profile.history)
    expect(stale.snapshot.pendingRequest).toBeNull()
  })

  it('invalidates pending requests when their profile or source tab changes', async () => {
    const adapter = new DemoBrowserAdapter()
    const initial = await adapter.getSnapshot('owner')
    const tab = initial.profile.tabs[0]
    expect(tab).toBeDefined()

    const pending = adapter.requestRedirect('owner', tab.id)
    expect(pending.snapshot.pendingRequest).not.toBeNull()
    await adapter.getSnapshot('family')
    const staleProfile = adapter.approveRequest('owner', pending.snapshot.pendingRequest!.id)
    expect(staleProfile.ok).toBe(false)
    if (staleProfile.ok) throw new Error('a profile switch must expire the pending request')
    expect(staleProfile.reason).toContain('expired')

    const owner = await adapter.getSnapshot('owner')
    const ownerTab = owner.profile.tabs[0]
    const secondPending = adapter.requestPopup('owner', ownerTab.id)
    await adapter.closeTab('owner', ownerTab.id)
    const staleTab = adapter.approveRequest('owner', secondPending.snapshot.pendingRequest!.id)
    expect(staleTab.ok).toBe(false)
    if (staleTab.ok) throw new Error('closing the source tab must expire the pending request')
    expect(staleTab.reason).toContain('expired')
  })

  it('destroys private partitions and pending requests at the end of private browsing', async () => {
    const adapter = new DemoBrowserAdapter()
    const privateInitial = await adapter.getSnapshot('owner', true)
    const privateTab = privateInitial.profile.tabs[0]
    expect(privateTab).toBeDefined()
    const privatePage = await adapter.navigate('owner', privateTab.id, 'media.farside.test', true)
    expect(privatePage.ok).toBe(true)
    const pending = adapter.requestPopup('owner', privateTab.id, true)
    expect(pending.snapshot.pendingRequest).not.toBeNull()

    const ended = await adapter.endPrivateSession('owner')
    expect(ended.privateMode).toBe(false)
    expect(ended.profile.history).toContain('docs.farside.test')
    expect(ended.profile.history).not.toContain('media.farside.test')
    expect(ended.profile.tabs).toHaveLength(1)
    expect(ended.profile.tabs[0]?.url).toBe('')
    expect(ended.pendingRequest).toBeNull()

    const restartedPrivate = await adapter.getSnapshot('owner', true)
    expect(restartedPrivate.profile.tabs).toHaveLength(1)
    expect(restartedPrivate.profile.tabs[0]?.url).toBe('')
  })

  it('models session and demo-auth transitions without claiming a live browser', async () => {
    const adapter = new DemoBrowserAdapter()
    const capacity = await adapter.setSessionStatus('capacity', 'owner')
    expect(capacity.session.status).toBe('capacity')
    expect(capacity.transport).toBe('unavailable')

    const reconnected = await adapter.reconnectSession('owner')
    expect(reconnected.session.status).toBe('ready')
    expect(reconnected.transport).toBe('simulated')

    const locked = await adapter.lockSession('owner')
    expect(locked.profile.authState).toBe('locked')
    const signedOut = await adapter.signOut('owner')
    expect(signedOut.profile.authState).toBe('signed-out')
    expect(signedOut.session.status).toBe('unavailable')
    expect(signedOut.session.detail).toContain('unavailable')
  })

  it('stores only explicit local control settings', async () => {
    const adapter = new DemoBrowserAdapter()
    const changed = await adapter.setControl('owner', 'quality', '720p')
    expect(changed.profile.settings.quality).toBe('720p')
    expect(changed.notice).toContain('local simulation')
    const muted = await adapter.setControl('owner', 'muted', false)
    expect(muted.profile.settings.muted).toBe(false)
    expect(muted.profile.settings.keyboardOpen).toBe(false)
  })
})
