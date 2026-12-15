import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { demoBrowserAdapter } from './adapters/browserAdapter'
import { Icon, type IconName } from './components/Icon'
import { TabCount } from './components/TabCount'
import { FIXTURE_META } from './fixtures'
import type { BrowserSnapshot, BrowserView, DemoAuthState, SessionState, ViewportPreset } from './types'

const navigation: Array<{ id: BrowserView; label: string; icon: IconName }> = [
  { id: 'home', label: 'Home', icon: 'home' },
  { id: 'tabs', label: 'Tabs', icon: 'tabs' },
  { id: 'bookmarks', label: 'Saved', icon: 'bookmark' },
  { id: 'history', label: 'History', icon: 'history' },
  { id: 'settings', label: 'Settings', icon: 'settings' },
]

const fixtureAddresses = Object.keys(FIXTURE_META)

export default function App() {
  const [snapshot, setSnapshot] = useState<BrowserSnapshot | null>(null)
  const [profileId, setProfileId] = useState('owner')
  const [privateMode, setPrivateMode] = useState(false)
  const [view, setView] = useState<BrowserView>('home')
  const [addressDraft, setAddressDraft] = useState('')
  const [addressEditing, setAddressEditing] = useState(false)
  const [libraryQuery, setLibraryQuery] = useState('')
  const [keyboardText, setKeyboardText] = useState('')
  const [accountOpen, setAccountOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState('')
  const generation = useRef(0)
  const busyToken = useRef<number | null>(null)
  const profileRef = useRef(profileId)
  const privateRef = useRef(privateMode)
  const addressRef = useRef<HTMLInputElement>(null)
  const addressDraftRef = useRef<string | null>(null)

  const profile = snapshot?.profile
  const activeTab = profile?.tabs.find((tab) => tab.id === profile.activeTabId)
  const activeView = view === 'page' && !activeTab?.url ? 'home' : view
  const saved = Boolean(activeTab?.url && profile?.bookmarks.includes(activeTab.url))
  const filteredHistory = useMemo(() => (profile?.history ?? []).filter((item) => item.toLowerCase().includes(libraryQuery.trim().toLowerCase())), [profile?.history, libraryQuery])
  const filteredBookmarks = useMemo(() => (profile?.bookmarks ?? []).filter((item) => item.toLowerCase().includes(libraryQuery.trim().toLowerCase())), [profile?.bookmarks, libraryQuery])

  const announce = (message: string) => {
    setToast(message)
    window.setTimeout(() => setToast(''), 2600)
  }

  useEffect(() => {
    const token = ++generation.current
    void demoBrowserAdapter.getSnapshot('owner').then((next) => {
      if (generation.current === token) setSnapshot(next)
    })
    return () => {
      generation.current += 1
      busyToken.current = null
    }
  }, [])

  const beginBusy = () => {
    const token = ++generation.current
    busyToken.current = token
    setBusy(true)
    return token
  }

  const finishBusy = (token: number) => {
    if (busyToken.current !== token) return
    busyToken.current = null
    setBusy(false)
  }

  const supersede = () => {
    generation.current += 1
    busyToken.current = null
    setBusy(false)
  }

  const apply = async (operation: Promise<BrowserSnapshot>, expectedProfile = profileRef.current, expectedPrivate = privateRef.current) => {
    const token = beginBusy()
    try {
      const next = await operation
      if (generation.current === token && profileRef.current === expectedProfile && privateRef.current === expectedPrivate) setSnapshot(next)
      return next
    } finally {
      finishBusy(token)
    }
  }

  const navigate = async (value = addressDraft) => {
    if (!profile || !activeTab) return
    const token = beginBusy()
    try {
      const result = await demoBrowserAdapter.navigate(profileId, activeTab.id, value, privateMode)
      if (generation.current !== token || profileRef.current !== profileId || privateRef.current !== privateMode) return
      setSnapshot(result.snapshot)
      addressDraftRef.current = null
      setAddressDraft('')
      setAddressEditing(false)
      if (result.ok) setView('page')
      else announce(result.reason)
    } finally {
      finishBusy(token)
    }
  }

  const switchProfile = async (nextId: string) => {
    supersede()
    profileRef.current = nextId
    privateRef.current = false
    setProfileId(nextId)
    setPrivateMode(false)
    addressDraftRef.current = null
    setAddressDraft('')
    setAddressEditing(false)
    setBusy(false)
    setKeyboardText('')
    setLibraryQuery('')
    setAccountOpen(false)
    setView('home')
    const token = ++generation.current
    const next = await demoBrowserAdapter.getSnapshot(nextId)
    if (generation.current === token && profileRef.current === nextId) setSnapshot(next)
  }

  const togglePrivate = async () => {
    const nextMode = !privateMode
    supersede()
    const token = ++generation.current
    privateRef.current = nextMode
    setPrivateMode(nextMode)
    addressDraftRef.current = null
    setAddressDraft('')
    setAddressEditing(false)
    setKeyboardText('')
    setLibraryQuery('')
    setView('home')
    const next = await demoBrowserAdapter.getSnapshot(profileId, nextMode)
    if (generation.current === token && privateRef.current === nextMode && profileRef.current === profileId) setSnapshot(next)
  }

  const endPrivate = async () => {
    supersede()
    const token = ++generation.current
    privateRef.current = false
    setPrivateMode(false)
    addressDraftRef.current = null
    setAddressDraft('')
    setAddressEditing(false)
    setBusy(false)
    setKeyboardText('')
    const next = await demoBrowserAdapter.endPrivateSession(profileId)
    if (generation.current === token && !privateRef.current && profileRef.current === profileId) setSnapshot(next)
    announce('Private tabs, history, drafts, and pending requests were cleared.')
    setView('home')
  }

  const submitNavigation = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const toolbarInput = event.currentTarget.elements.namedItem('browser-address')
    const value = toolbarInput instanceof HTMLInputElement ? addressDraftRef.current ?? toolbarInput.value : addressDraft
    void navigate(value)
  }

  if (!snapshot || !profile || !activeTab) return <main className="loading" aria-live="polite">Opening the local browser demo…</main>

  const visit = async (url: string) => {
    setAddressDraft(url)
    await navigate(url)
  }

  const runTabOperation = (operation: Promise<BrowserSnapshot>) => void apply(operation)

  const setAuth = async (state: DemoAuthState) => {
    supersede()
    const token = ++generation.current
    addressDraftRef.current = null
    setAddressDraft('')
    setAddressEditing(false)
    setKeyboardText('')
    setAccountOpen(false)
    if (privateMode) {
      privateRef.current = false
      setPrivateMode(false)
    }
    const next = await demoBrowserAdapter.setAuthState(profileId, state)
    if (generation.current === token && profileRef.current === profileId) setSnapshot(next)
    setView(state === 'signed-in' ? 'home' : 'settings')
  }

  const setScenario = async (status: SessionState['status']) => {
    supersede()
    const token = ++generation.current
    addressDraftRef.current = null
    if (status === 'expired') {
      privateRef.current = false
      setPrivateMode(false)
      setAddressDraft('')
      setAddressEditing(false)
      setKeyboardText('')
    }
    const next = await demoBrowserAdapter.setSessionStatus(status, profileId, status === 'expired' ? false : privateMode)
    if (generation.current === token && profileRef.current === profileId) setSnapshot(next)
  }

  const decideRequest = async (decision: 'approve' | 'deny') => {
    const request = snapshot.pendingRequest
    if (!request) return
    supersede()
    addressDraftRef.current = null
    setAddressDraft('')
    setAddressEditing(false)
    const result = demoBrowserAdapter.resolveRequest(profileId, request.id, decision, privateMode)
    setSnapshot(result.snapshot)
    if (result.ok && decision === 'approve') setView('page')
    if (!result.ok) announce(result.reason)
  }

  const updateControl = (key: 'keyboardOpen' | 'muted' | 'quality' | 'viewport' | 'touch', value: boolean | string) => {
    const normalized = key === 'quality' ? value as 'auto' | 'low' | '480p' | '720p'
      : key === 'viewport' ? value as ViewportPreset
        : key === 'touch' ? value as 'simulated' | 'unavailable'
          : Boolean(value)
    runTabOperation(demoBrowserAdapter.setControl(profileId, key, normalized as never, privateMode))
    if (key === 'keyboardOpen' && !value) setKeyboardText('')
  }

  const statusLabel = profile.authState === 'locked' ? 'Session locked' : profile.authState === 'signed-out' ? 'Signed out · demo' : snapshot.session.label
  const compactStatus = profile.authState === 'locked' ? 'Locked' : profile.authState === 'signed-out' ? 'Signed out' : snapshot.session.status === 'capacity' ? 'Capacity' : snapshot.session.status[0]?.toUpperCase() + snapshot.session.status.slice(1)
  const request = snapshot.pendingRequest
  return <div className={`browser-app ${privateMode ? 'is-private' : ''}`} data-testid="browser-demo" data-viewport={profile.settings.viewport}>
    <header className="topbar">
      <a className="brand" href="#home" onClick={(event) => { event.preventDefault(); setView('home') }} aria-label="Farside home">
        <span className="brand-mark" aria-hidden="true">f</span><span>farside</span>
      </a>
      <span className="demo-badge"><i aria-hidden="true" /> DEMO · local only</span>
      {privateMode && <span className="private-badge" data-testid="private-indicator">Private · temporary</span>}
      <div className="topbar-actions">
        <span className={`session-pill session-${profile.authState === 'locked' ? 'locked' : snapshot.session.status}`} data-testid="session-status" title={snapshot.session.detail}>
          <i aria-hidden="true" />{compactStatus}
        </span>
        <button className="account-button" type="button" aria-expanded={accountOpen} aria-controls="account-panel" data-testid="profile-menu" onClick={() => setAccountOpen((open) => !open)}>
          <span className="account-avatar">{profile.initials}</span><span className="account-name">{profile.name}</span><Icon name="chevron" size={15} />
        </button>
      </div>
      {accountOpen && <section className="account-panel" id="account-panel" aria-label="Demo account" data-testid="session-menu">
        <label>Demo profile<select aria-label="Demo profile" data-testid="switch-profile" value={profileId} onChange={(event) => void switchProfile(event.target.value)}>
          <option value="owner">Owner demo</option><option value="family">Family demo</option>
        </select></label>
        <p>Profile switching is a local fixture. It does not sign in or isolate real users.</p>
        <div className="account-actions">
          <button type="button" data-testid="lock-session" onClick={() => void setAuth('locked')}>Lock session</button>
          <button type="button" data-testid="sign-out" onClick={() => void setAuth('signed-out')}>Sign out</button>
          <button type="button" data-testid="end-session" onClick={() => void setAuth('ended')}>End session</button>
        </div>
      </section>}
    </header>

    <main className="workspace">
      <section className="browser-frame" aria-label="Farside browser">
        <div className="browser-tabbar">
          <div className="tab-strip" aria-label="Open browser tabs">
            {profile.tabs.map((tab, index) => <div key={tab.id} className={`browser-tab ${tab.id === activeTab.id ? 'is-active' : ''}`} data-testid="browser-tab">
              <button className="tab-select" type="button" aria-current={tab.id === activeTab.id ? 'page' : undefined} aria-label={`Select tab ${tab.title}`} data-testid="tab-select" onClick={() => { runTabOperation(demoBrowserAdapter.selectTab(profileId, tab.id, privateMode)); setView(tab.url ? 'page' : 'home') }}>
                <span className="tab-favicon" aria-hidden="true">{tab.url ? '◈' : '○'}</span><span className="tab-title">{tab.title}</span>
              </button>
              <button className="tab-close" type="button" aria-label={`Close tab ${tab.title}`} data-testid="close-tab" onClick={() => runTabOperation(demoBrowserAdapter.closeTab(profileId, tab.id, privateMode))}><Icon name="close" size={15} /></button>
              {index === profile.tabs.length - 1 && <span className="sr-only">Last open tab</span>}
            </div>)}
          </div>
          <button className="new-tab" type="button" aria-label="New tab" data-testid="new-tab" onClick={() => { runTabOperation(demoBrowserAdapter.newTab(profileId, privateMode)); setView('home') }}><Icon name="plus" size={17} /></button>
          <button className="tab-count-button" type="button" aria-label={`${profile.tabs.length} open tabs`} onClick={() => setView('tabs')}><TabCount count={profile.tabs.length} /></button>
        </div>

        <div className="browser-toolbar">
          <button className="toolbar-button" type="button" aria-label="Go back" data-testid="back-button" disabled={!activeTab.url || activeTab.historyIndex <= 0 || busy} onClick={() => runTabOperation(demoBrowserAdapter.back(profileId, activeTab.id, privateMode))}><Icon name="back" /></button>
          <button className="toolbar-button" type="button" aria-label="Go forward" data-testid="forward-button" disabled={activeTab.historyIndex >= activeTab.historyStack.length - 1 || busy} onClick={() => runTabOperation(demoBrowserAdapter.forward(profileId, activeTab.id, privateMode))}><Icon name="forward" /></button>
          <button className="toolbar-button reload-button" type="button" aria-label="Reload page" data-testid="reload-button" disabled={!activeTab.url || busy} onClick={() => runTabOperation(demoBrowserAdapter.reload(profileId, activeTab.id, privateMode))}><Icon name="reload" /></button>
          <form className="address-form" onSubmit={submitNavigation}>
            <span className="address-indicator" aria-hidden="true"><Icon name="lock" size={15} /></span>
            <label className="sr-only" htmlFor="browser-address">Search or enter address</label>
            <input id="browser-address" name="browser-address" ref={addressRef} data-testid="address-input" aria-label="Search or enter address" autoComplete="off" spellCheck={false} placeholder="Search or enter a local address" value={addressEditing ? addressDraft : activeTab.url} onFocus={() => { addressDraftRef.current = activeTab.url; setAddressDraft(activeTab.url); setAddressEditing(true) }} onBlur={(event) => { addressDraftRef.current = event.currentTarget.value; if (!busy) setAddressEditing(false) }} onChange={(event) => { addressDraftRef.current = event.target.value; setAddressDraft(event.target.value) }} />
            {activeTab.url && <button type="button" className={`bookmark-button ${saved ? 'is-saved' : ''}`} aria-label={saved ? 'Remove bookmark' : 'Save bookmark'} data-testid="bookmark-toggle" onClick={() => runTabOperation(demoBrowserAdapter.toggleBookmark(profileId, activeTab.url, privateMode))}><Icon name="bookmark" size={17} /></button>}
            <button className="go-button" type="submit" disabled={busy}>Go</button>
          </form>
          <button className="toolbar-button control-trigger" type="button" aria-label="Browser controls" aria-expanded={view === 'settings'} onClick={() => setView('settings')}><Icon name="more" /></button>
        </div>

        {request && <section className={`request-panel request-${request.kind}`} role="alert" data-testid={`${request.kind}-notice`}>
          <div className="request-icon"><Icon name="shield" size={18} /></div>
          <div className="request-copy"><strong>{request.kind === 'popup' ? 'Popup held for review' : 'Redirect held for review'}</strong><span>{request.message} Only the bundled {request.target} fixture can open; no external destination is allowed.</span></div>
          <div className="request-actions" data-testid={`${request.kind}-decision`}>
            <button type="button" className="quiet-button" data-testid={`deny-${request.kind}`} onClick={() => void decideRequest('deny')}>Deny</button>
            <button type="button" className="primary-button" data-testid={`approve-${request.kind}`} onClick={() => void decideRequest('approve')}>Approve local fixture</button>
          </div>
        </section>}

        {(snapshot.session.status !== 'ready' || profile.authState !== 'signed-in') && <div className={`state-banner state-${snapshot.session.status}`}>
          <span className="state-indicator" aria-hidden="true" /><div><strong>{profile.authState === 'locked' ? 'Demo session locked' : profile.authState === 'signed-out' ? 'Signed out of demo' : statusLabel}</strong><p>{snapshot.session.detail} No remote browser is connected.</p></div>
          {snapshot.session.status === 'expired' || snapshot.session.status === 'error' || snapshot.session.status === 'paused' || snapshot.session.status === 'capacity' || snapshot.session.status === 'reconnecting' ? <button type="button" data-testid="reconnect-session" onClick={() => runTabOperation(demoBrowserAdapter.reconnectSession(profileId, privateMode))}>Reconnect demo</button> : null}
          {profile.authState === 'locked' && <button type="button" onClick={() => void setAuth('signed-in')}>Unlock demo</button>}
        </div>}

        <div className="browser-content" data-testid="browser-content">
          {activeView === 'home' && <section className="home-view" aria-labelledby="home-heading">
            <div className="home-copy"><p className="eyebrow">Local browser preview</p><h1 id="home-heading">A quieter place to browse.</h1><p>Open a bundled sample page to explore the browser controls. Nothing here visits the public internet.</p></div>
            <form className="home-search" onSubmit={submitNavigation}>
              <Icon name="search" size={18} /><label className="sr-only" htmlFor="home-address">Search local pages</label>
              <input id="home-address" aria-label="Search local pages" placeholder="Search or enter a local address" value={addressDraft} onChange={(event) => setAddressDraft(event.target.value)} />
              <button className="primary-button" type="submit" disabled={busy}>Go</button>
            </form>
            <div className="section-heading"><h2>Sample pages</h2><span>3 local fixtures</span></div>
            <div className="quick-links">
              {fixtureAddresses.map((url) => <button className="quick-link" type="button" key={url} onClick={() => void visit(url)}>
                <span className="quick-icon"><Icon name={url.startsWith('docs') ? 'bookmark' : url.startsWith('media') ? 'play' : 'shield'} size={17} /></span>
                <span className="quick-copy"><strong>{FIXTURE_META[url]?.title}</strong><small>{url}</small></span><Icon name="arrow" size={16} />
              </button>)}
            </div>
            <p className="privacy-note"><Icon name="shield" size={16} /> Local fixtures only · no streaming or real remote session</p>
          </section>}

          {activeView === 'page' && <DemoPage fixture={activeTab.fixture} address={activeTab.url} touchSupport={profile.settings.touch} onPopup={() => { const result = demoBrowserAdapter.requestPopup(profileId, activeTab.id, privateMode); setSnapshot(result.snapshot) }} onRedirect={() => { const result = demoBrowserAdapter.requestRedirect(profileId, activeTab.id, privateMode); setSnapshot(result.snapshot) }} />}

          {activeView === 'tabs' && <section className="list-view" aria-labelledby="tabs-heading">
            <div className="view-heading"><p className="eyebrow">Browser</p><h1 id="tabs-heading">Open tabs</h1><p>{profile.tabs.length} tabs in this {privateMode ? 'temporary private' : 'demo'} profile.</p></div>
            <ul className="library-list">{profile.tabs.map((tab) => <li key={tab.id}><span className="list-favicon"><Icon name={tab.url ? 'tabs' : 'home'} size={16} /></span><span className="list-copy"><strong>{tab.title}</strong><small>{tab.url || 'New tab'}</small></span><button className="quiet-button" type="button" data-testid="tab-select" onClick={() => { runTabOperation(demoBrowserAdapter.selectTab(profileId, tab.id, privateMode)); setView(tab.url ? 'page' : 'home') }}>Switch</button><button className="icon-button" type="button" aria-label={`Close tab ${tab.title}`} onClick={() => runTabOperation(demoBrowserAdapter.closeTab(profileId, tab.id, privateMode))}><Icon name="close" /></button></li>)}</ul>
            <button className="quiet-button add-tab-button" type="button" onClick={() => { runTabOperation(demoBrowserAdapter.newTab(profileId, privateMode)); setView('home') }}>New tab</button>
          </section>}

          {(activeView === 'history' || activeView === 'bookmarks') && <section className="list-view" aria-labelledby="library-heading">
            <div className="view-heading"><p className="eyebrow">Your library · {privateMode ? 'temporary session' : 'demo profile'}</p><h1 id="library-heading">{activeView === 'history' ? 'History' : 'Saved pages'}</h1><p>{privateMode ? 'Private visits stay in this temporary session and are cleared when it ends.' : 'These synthetic entries stay in this browser tab only.'}</p></div>
            <label className="library-search"><Icon name="search" size={16} /><span className="sr-only">{activeView === 'history' ? 'Search history' : 'Search bookmarks'}</span><input aria-label={activeView === 'history' ? 'Search history' : 'Search bookmarks'} data-testid={activeView === 'history' ? 'history-search' : 'bookmark-search'} placeholder={`Search ${activeView}`} value={libraryQuery} onChange={(event) => setLibraryQuery(event.target.value)} /></label>
            {activeView === 'history' ? <div className="library-results" data-testid="history-list">{filteredHistory.length ? <ul className="library-list">{filteredHistory.map((url) => <li key={url}><span className="list-favicon"><Icon name="history" size={16} /></span><span className="list-copy"><strong>{FIXTURE_META[url]?.title ?? url}</strong><small>{url}</small></span><button className="quiet-button" type="button" onClick={() => void visit(url)}>Open</button></li>)}</ul> : <EmptyState title={libraryQuery ? 'No matching history' : 'No history yet'} detail={privateMode ? 'Your temporary history appears here.' : 'Open one of the bundled sample pages to add a visit.'} />}</div> : <div className="library-results" data-testid="bookmark-list">{filteredBookmarks.length ? <ul className="library-list">{filteredBookmarks.map((url) => <li key={url}><span className="list-favicon"><Icon name="bookmark" size={16} /></span><span className="list-copy"><strong>{FIXTURE_META[url]?.title ?? url}</strong><small>{url}</small></span><button className="quiet-button" type="button" onClick={() => void visit(url)}>Open</button><button className="icon-button" type="button" aria-label={`Remove bookmark ${url}`} data-testid="remove-bookmark" onClick={() => runTabOperation(demoBrowserAdapter.toggleBookmark(profileId, url, privateMode))}><Icon name="close" /></button></li>)}</ul> : <EmptyState title={libraryQuery ? 'No matching saved pages' : 'No saved pages yet'} detail="Save a local sample page to keep it here." />}</div>}
            {activeView === 'history' && <button className="quiet-button destructive-quiet" type="button" data-testid="clear-history" disabled={filteredHistory.length === 0 && !profile.history.length} onClick={() => { setLibraryQuery(''); runTabOperation(demoBrowserAdapter.clearHistory(profileId, privateMode)) }}>Clear history</button>}
          </section>}

          {activeView === 'settings' && <section className="list-view settings-view" aria-labelledby="settings-heading" data-testid="settings-panel">
            <div className="view-heading"><p className="eyebrow">Preferences</p><h1 id="settings-heading">Browser settings</h1><p>Local controls for the interface demo. Nothing here controls a remote browser.</p></div>
            <div className="settings-group"><h2>Demo session</h2>
              <div className="setting-row"><span><strong>Session state</strong><small data-testid="session-status-detail">{snapshot.session.detail}</small></span><select aria-label="Session scenario" data-testid="session-scenario" value={snapshot.session.status} onChange={(event) => void setScenario(event.target.value as SessionState['status'])}>{(['connecting', 'ready', 'reconnecting', 'paused', 'expired', 'capacity', 'error'] as const).map((status) => <option key={status} value={status}>{status === 'capacity' ? 'Capacity reached' : status[0].toUpperCase() + status.slice(1)}</option>)}</select></div>
              <div className="setting-row"><span><strong>Session status</strong><small>Remote Firefox transport</small></span><span className="enabled-pill" data-testid="session-status-copy">Unavailable · demo only</span></div>
              <button className="quiet-button" type="button" data-testid="reconnect-session" disabled={snapshot.session.status === 'ready'} onClick={() => runTabOperation(demoBrowserAdapter.reconnectSession(profileId, privateMode))}>Reconnect demo session</button>
            </div>
            <div className="settings-group" data-testid="control-sheet"><h2>Local controls</h2>
              <div className="setting-row"><span><strong>On-screen keyboard</strong><small>Local text entry only · remote keyboard unavailable. This field supports composition and selection.</small></span><button className={`switch ${profile.settings.keyboardOpen ? 'switch-on' : ''}`} type="button" role="switch" aria-checked={profile.settings.keyboardOpen} aria-label="Keyboard control · simulated" data-testid="keyboard-control" onClick={() => updateControl('keyboardOpen', !profile.settings.keyboardOpen)}>{profile.settings.keyboardOpen ? 'On' : 'Off'}</button></div>
              {profile.settings.keyboardOpen && <div className="keyboard-simulation"><label htmlFor="local-keyboard">Local keyboard buffer</label><textarea id="local-keyboard" value={keyboardText} onChange={(event) => setKeyboardText(event.target.value)} placeholder="Text stays on this page and is never sent" autoCapitalize="sentences" autoCorrect="on" /><button type="button" className="quiet-button" onClick={() => setKeyboardText('')}>Clear typed text</button></div>}
              <div className="setting-row"><span><strong>Audio</strong><small>Mute preference only · no media stream is connected</small></span><button className={`switch ${!profile.settings.muted ? 'switch-on' : ''}`} type="button" role="switch" aria-checked={!profile.settings.muted} aria-label="Audio control · simulated" data-testid="audio-control" onClick={() => updateControl('muted', !profile.settings.muted)}>{profile.settings.muted ? 'Muted' : 'Unmuted'}</button></div>
              <div className="setting-row"><label htmlFor="quality-control"><strong>Quality</strong><small>Preference preview only · not a stream setting</small></label><select id="quality-control" aria-label="Quality control · simulated" data-testid="quality-control" value={profile.settings.quality} onChange={(event) => updateControl('quality', event.target.value)}><option value="auto">Auto</option><option value="low">Low</option><option value="480p">480p</option><option value="720p">720p</option></select></div>
              <div className="setting-row"><label htmlFor="viewport-control"><strong>Viewport</strong><small>Changes this synthetic preview layout only</small></label><select id="viewport-control" aria-label="Viewport control · simulated" data-testid="viewport-control" value={profile.settings.viewport} onChange={(event) => updateControl('viewport', event.target.value)}><option value="phone">Phone</option><option value="tablet">Tablet</option><option value="desktop">Desktop</option></select></div>
              <div className="setting-row"><span><strong>Touch input</strong><small>When simulated, a tap on a sample page reports a local content coordinate. Long-press, pinch, drag, and remote touch are unavailable.</small></span><select aria-label="Touch control · simulated" data-testid="touch-control" value={profile.settings.touch} onChange={(event) => updateControl('touch', event.target.value)}><option value="simulated">Simulated</option><option value="unavailable">Unavailable</option></select></div>
            </div>
            <div className="settings-group"><h2>Privacy and support</h2>
              <div className="setting-row"><span><strong>Popup and redirect requests</strong><small>Blocked until you approve the matching local fixture once.</small></span><span className="enabled-pill">Review first</span></div>
              <div className="setting-row"><span><strong>Browser protection</strong><small>No Firefox/uBlock engine or measured ad-block count is connected.</small></span><span className="enabled-pill">Unavailable</span></div>
              <div className="demo-callout">The profile selector is a demonstration fixture, not authentication or user isolation. No remote browser, streaming, clipboard access, TLS verification, or anonymity guarantee is present.</div>
              <p className="support-copy">Current demo status: <strong>{snapshot.session.detail}</strong></p>
            </div>
          </section>}
        </div>

        <nav className="bottom-nav" aria-label="Browser navigation">{navigation.map((item) => <button key={item.id} className={activeView === item.id ? 'nav-active' : ''} type="button" aria-current={activeView === item.id ? 'page' : undefined} data-testid={`${item.id}-nav`} onClick={() => { setView(item.id); setLibraryQuery('') }}><Icon name={item.icon} size={18} /><span>{item.label}</span></button>)}
          <button className={`private-nav ${privateMode ? 'nav-active' : ''}`} type="button" aria-pressed={privateMode} data-testid="private-toggle" onClick={() => void togglePrivate()}><Icon name="shield" size={18} /><span>{privateMode ? 'Private on' : 'Private'}</span></button>
          {privateMode && <button className="end-private-button" type="button" aria-label="End private session" data-testid="end-private" onClick={() => void endPrivate()}><span className="end-private-full">End private session</span><span className="end-private-short" aria-hidden="true">End</span></button>}
        </nav>
      </section>
      <footer className="demo-footer"><span className="demo-indicator" aria-hidden="true" /> DEMO · no streaming, remote session, or real navigation</footer>
    </main>
    {toast && <div className="toast" role="status">{toast}</div>}
  </div>
}

function DemoPage({ fixture, address, touchSupport, onPopup, onRedirect }: { fixture: string; address: string; touchSupport: 'simulated' | 'unavailable'; onPopup: () => void; onRedirect: () => void }) {
  const [touchPoint, setTouchPoint] = useState<{ x: number; y: number } | null>(null)
  const recordLocalTouch = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (touchSupport !== 'simulated' || event.pointerType === 'mouse') return
    const bounds = event.currentTarget.getBoundingClientRect()
    if (bounds.width <= 0 || bounds.height <= 0) return
    const x = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width))
    const y = Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height))
    setTouchPoint({ x: Math.round(x * 100), y: Math.round(y * 100) })
  }
  const copy: Record<string, { title: string; body: string; mark: string }> = {
    docs: { title: 'Farside docs', body: 'A small local page fixture for trying browser controls.', mark: 'f' },
    media: { title: 'Media room', body: 'A sample page for checking the synthetic browser viewport. No media plays.', mark: '◉' },
    status: { title: 'Session status', body: 'Connection details are local labels, not a remote browser session.', mark: '◌' },
    home: { title: 'New tab', body: 'Choose one of the bundled pages to begin.', mark: 'f' },
  }
  const page = copy[fixture] ?? copy.docs
  return <article className="sample-page" data-testid="fixture-content" aria-label={`${page.title} local fixture`}>
    <div className="sample-topline"><span className="secure-label"><Icon name="lock" size={14} /> Local fixture · not a live security indicator</span><span>{address}</span></div>
    <div className="sample-body" role="region" aria-label="Local sample content" data-testid="touch-surface" onPointerDown={recordLocalTouch}><span className="sample-mark" aria-hidden="true">{page.mark}</span><p className="eyebrow">Synthetic sample page</p><h1>{page.title}</h1><p>{page.body}</p><div className="sample-rule" /><h2>Try a browser request</h2><p>These sample requests stay in this local app. They cannot open a public website.</p>
      <div className="touch-feedback" data-testid="touch-feedback" role="status" aria-live="polite">{touchSupport === 'unavailable' ? 'Touch simulation is unavailable.' : touchPoint ? `Local touch point: ${touchPoint.x}% across and ${touchPoint.y}% down this sample content. Nothing was sent to a remote session.` : 'Tap sample content to preview a local touch point.'}</div>
      {touchPoint && touchSupport === 'simulated' && <span className="touch-marker" aria-hidden="true" style={{ left: `${touchPoint.x}%`, top: `${touchPoint.y}%` }} />}
      <div className="sample-actions"><button className="quiet-button" type="button" data-testid="popup-request" onClick={onPopup}>Request local popup</button><button className="quiet-button" type="button" data-testid="redirect-request" onClick={onRedirect}>Request local redirect</button></div>
    </div>
  </article>
}

function EmptyState({ title, detail }: { title: string; detail: string }) {
  return <div className="empty-state"><span aria-hidden="true">○</span><h2>{title}</h2><p>{detail}</p></div>
}
