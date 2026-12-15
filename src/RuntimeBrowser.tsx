import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon } from './components/Icon'

type BrowserSession = { id: string; mode: 'persistent' | 'private'; state: string; expiresAt: string; streamToken: string } | null
type BrowserTab = { id: number; windowId: number; index: number; active: boolean; title: string; url: string }
type LibraryEntry = { title: string; url: string; lastVisitTime?: number }
type LibraryStatus = 'waiting' | 'fresh' | 'stale' | 'private' | 'unsupported'
type ApiError = { error?: { message?: string } }

class RuntimeApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

function tabDestination(value: string) {
  try {
    const url = new URL(value)
    if (url.protocol === 'http:' || url.protocol === 'https:') return url.host
  } catch { /* An unavailable location leaves the address field empty. */ }
  return ''
}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', ...init?.headers } })
  let result: T & ApiError = {} as T & ApiError
  if (response.status !== 204) {
    try {
      result = await response.json() as T & ApiError
    } catch {
      throw new RuntimeApiError('Farside returned an invalid response. Try again.', response.status)
    }
  }
  if (!response.ok) throw new RuntimeApiError(result.error?.message ?? 'The request could not be completed', response.status)
  return result
}

function FirefoxVideo({ token, recordActivity, expanded, toggleExpanded, restoreControls, audioEnabled, volume, setAudioEnabled, setVolume }: {
  token: string
  recordActivity: () => void
  expanded: boolean
  toggleExpanded: () => void
  restoreControls: () => void
  audioEnabled: boolean
  volume: number
  setAudioEnabled: (enabled: boolean) => void
  setVolume: (volume: number) => void
}) {
  const [status, setStatus] = useState<'waiting' | 'delayed' | 'ready'>('waiting')
  const frame = useRef<HTMLIFrameElement>(null)
  const frameListeners = useRef<AbortController | null>(null)

  useEffect(() => () => frameListeners.current?.abort(), [])

  useEffect(() => {
    if (status !== 'waiting') return
    const timer = window.setTimeout(() => setStatus((current) => current === 'waiting' ? 'delayed' : current), 15_000)
    return () => window.clearTimeout(timer)
  }, [status])

  useEffect(() => {
    if (status !== 'ready' || !frame.current?.contentDocument) return
    const engine = frame.current.contentWindow
    engine?.postMessage({ type: 'setVolume', value: volume / 100 }, window.location.origin)
    engine?.postMessage({ type: 'pipelineControl', pipeline: 'audio', enabled: audioEnabled }, window.location.origin)
  }, [status, audioEnabled, volume])

  const unlockAudio = () => {
    if (!frame.current?.contentDocument) return
    // Invoke Selkies' playback gesture handler while the user's tap is active.
    frame.current.contentWindow?.dispatchEvent(new Event('click'))
  }

  const observeFrame = (frame: HTMLIFrameElement) => {
    frameListeners.current?.abort()
    const frameDocument = frame.contentDocument
    if (!frameDocument) return
    const listeners = new AbortController()
    frameListeners.current = listeners
    const { signal } = listeners
    frameDocument.addEventListener('pointerdown', recordActivity, { passive: true, signal })
    frameDocument.addEventListener('keydown', (event) => {
      recordActivity()
      if (event.key === 'Escape') restoreControls()
    }, { capture: true, signal })
    frameDocument.addEventListener('touchstart', recordActivity, { passive: true, signal })

    const mediaEvents = ['loadeddata', 'playing', 'timeupdate']
    const checkVideo = () => {
      const video = frameDocument.querySelector('video')
      if (!video || video.readyState < 2 || video.videoWidth <= 0) return
      setStatus('ready')
      for (const event of mediaEvents) frameDocument.removeEventListener(event, checkVideo, true)
    }
    for (const event of mediaEvents) frameDocument.addEventListener(event, checkVideo, { capture: true, signal })
    checkVideo()
  }

  const openKeyboard = () => {
    // Focus Selkies' input during the tap so the browser can open its keyboard.
    const input = frame.current?.contentDocument?.querySelector<HTMLInputElement>('input#keyboard-input-assist')
    if (!input) return
    input.setAttribute('aria-label', 'Remote Firefox text input')
    input.removeAttribute('aria-hidden')
    input.addEventListener('blur', () => input.setAttribute('aria-hidden', 'true'), { once: true })
    input.focus({ preventScroll: true })
    recordActivity()
  }

  const expandedAction = expanded ? 'Restore browser controls' : 'Expand browser view'
  return <>
    <iframe ref={frame} className="runtime-frame" data-testid="engine-frame" src={`/engine/#token=${encodeURIComponent(token)}`}
      title="Remote Firefox browser" allow="autoplay; fullscreen" referrerPolicy="no-referrer"
      onLoad={(event) => observeFrame(event.currentTarget)} onError={() => setStatus('delayed')} />
    {(status === 'ready' || expanded) && <div className="runtime-video-controls">
      <button type="button" aria-label={expandedAction} title={expandedAction} onClick={toggleExpanded}>
        <Icon name={expanded ? 'minimize' : 'maximize'} size={22} />
      </button>
      {status === 'ready' && <button type="button" className="runtime-keyboard" aria-label="Open remote keyboard" title="Open remote keyboard" onClick={openKeyboard}>
        <Icon name="keyboard" size={22} />
      </button>}
      {status === 'ready' && <>
        <button type="button" aria-label={audioEnabled ? 'Mute audio' : 'Unmute audio'}
          onClick={() => { unlockAudio(); setAudioEnabled(!audioEnabled) }}>
          <Icon name={audioEnabled ? 'volume' : 'mute'} size={22} />
        </button>
        {audioEnabled && <input className="runtime-volume" type="range" aria-label="Remote audio volume"
          min={0} max={100} value={volume} onPointerUp={unlockAudio}
          onChange={(event) => { unlockAudio(); setVolume(event.currentTarget.valueAsNumber) }} />}
      </>}
    </div>}
    {status !== 'ready' && <p className="runtime-video-status" role="status" data-testid="runtime-video-status">
      {status === 'waiting' ? 'Waiting for Firefox video…' : 'Firefox video is taking longer than expected. Try Reconnect.'}
    </p>}
  </>
}

export function RuntimeBrowser() {
  const [online, setOnline] = useState(() => navigator.onLine)
  const [authenticated, setAuthenticated] = useState(false)
  const [csrf, setCsrf] = useState('')
  const [session, setSession] = useState<BrowserSession>(null)
  const [browserTabs, setBrowserTabs] = useState<BrowserTab[]>([])
  const [tabsFresh, setTabsFresh] = useState(false)
  const [history, setHistory] = useState<LibraryEntry[]>([])
  const [bookmarks, setBookmarks] = useState<LibraryEntry[]>([])
  const [historyStatus, setHistoryStatus] = useState<LibraryStatus>('waiting')
  const [bookmarksStatus, setBookmarksStatus] = useState<LibraryStatus>('waiting')
  const [address, setAddress] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [mode, setMode] = useState<'persistent' | 'private'>('persistent')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [starting, setStarting] = useState(false)
  const [frameKey, setFrameKey] = useState(0)
  const [audioEnabled, setAudioEnabled] = useState(false)
  const [volume, setVolume] = useState(70)
  const [expandedView, setExpandedView] = useState(false)
  const sessionRef = useRef<BrowserSession>(session)
  sessionRef.current = session
  const browserPanel = useRef<HTMLDetailsElement>(null)
  const activeSessionId = session?.id
  const activeSessionState = session?.state
  const expanded = expandedView && online && activeSessionState === 'ready'
  const restoreControls = useCallback(() => setExpandedView(false), [])
  const lastActivitySent = useRef(0)
  const foregroundRefreshInFlight = useRef(false)
  const statusRefreshInFlight = useRef(false)
  const tabsRefreshInFlight = useRef(false)
  const sessionActionVersion = useRef(0)
  const sessionReadVersion = useRef(0)
  const sessionActionInProgress = useRef(false)

  // Navigation text and tab metadata can reveal browsing activity. Drop them
  // whenever a session ends or changes, including account/session recovery.
  useEffect(() => {
    setAddress('')
    setBrowserTabs([])
    setTabsFresh(false)
    setHistory([])
    setBookmarks([])
    setHistoryStatus('waiting')
    setBookmarksStatus('waiting')
    setExpandedView(false)
    setAudioEnabled(false)
    setVolume(70)
    if (browserPanel.current) browserPanel.current.open = false
  }, [activeSessionId])

  useEffect(() => {
    if (activeSessionState !== 'ready') restoreControls()
  }, [activeSessionState, restoreControls])

  const refreshSession = useCallback(async () => {
    const current = await api<{ session: BrowserSession }>('/api/v1/sessions/current')
    setSession(current.session)
    return current.session
  }, [])

  const refreshFromForeground = useCallback(async (forceOnline = false) => {
    if (!authenticated || (!online && !forceOnline) || document.visibilityState !== 'visible' || foregroundRefreshInFlight.current || sessionActionInProgress.current) return
    foregroundRefreshInFlight.current = true
    const actionVersion = sessionActionVersion.current
    const readVersion = ++sessionReadVersion.current
    try {
      const current = await api<{ session: BrowserSession }>('/api/v1/sessions/current')
      if (actionVersion !== sessionActionVersion.current || readVersion !== sessionReadVersion.current) return
      const previous = sessionRef.current
      setSession(current.session)
      setError('')
      // Keep an unlocked AudioContext when Selkies can resume the same stream.
      if (current.session && (forceOnline || current.session.id !== previous?.id
        || current.session.streamToken !== previous?.streamToken)) setFrameKey((key) => key + 1)
    } catch (caught) {
      if (actionVersion !== sessionActionVersion.current || readVersion !== sessionReadVersion.current) return
      if (caught instanceof RuntimeApiError && caught.status === 401) {
        setAuthenticated(false)
        setCsrf('')
        setSession(null)
        setError('Your sign-in session expired. Sign in again.')
      } else {
        setError(caught instanceof Error ? caught.message : 'Could not restore the browser session.')
      }
    } finally {
      foregroundRefreshInFlight.current = false
    }
  }, [authenticated, online])

  useEffect(() => {
    let mounted = true
    const goOffline = () => {
      setOnline(false)
      restoreControls()
    }
    window.addEventListener('offline', goOffline)
    void api<{ authenticated: boolean; csrfToken?: string }>('/api/v1/auth/session')
      .then(async (result) => {
        if (!mounted) return
        setAuthenticated(result.authenticated)
        setCsrf(result.csrfToken ?? '')
        if (result.authenticated) await refreshSession()
      })
      .catch(() => { if (mounted) setAuthenticated(false) })
      .finally(() => { if (mounted) setBusy(false) })
    return () => { mounted = false; window.removeEventListener('offline', goOffline) }
  }, [refreshSession, restoreControls])

  useEffect(() => {
    const onVisibilityChange = () => { void refreshFromForeground() }
    const onOnline = () => {
      setOnline(true)
      void refreshFromForeground(true)
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    window.addEventListener('online', onOnline)
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange)
      window.removeEventListener('online', onOnline)
    }
  }, [refreshFromForeground])

  useEffect(() => {
    if (!authenticated || !online || !sessionRef.current) return
    let mounted = true
    const refreshStatus = async () => {
      if (statusRefreshInFlight.current || sessionActionInProgress.current) return
      statusRefreshInFlight.current = true
      const actionVersion = sessionActionVersion.current
      const readVersion = ++sessionReadVersion.current
      try {
        const current = await api<{ session: BrowserSession }>('/api/v1/sessions/current')
        if (!mounted || actionVersion !== sessionActionVersion.current || readVersion !== sessionReadVersion.current) return
        if (!current.session) {
          setSession(null)
          setError('The browser session ended or expired. Start a new session to continue.')
          return
        }
        setSession(current.session)
        setError('')
        if (current.session.streamToken !== sessionRef.current?.streamToken) setFrameKey((key) => key + 1)
      } catch (caught) {
        if (!mounted || actionVersion !== sessionActionVersion.current || readVersion !== sessionReadVersion.current) return
        if (caught instanceof RuntimeApiError && caught.status === 401) {
          setAuthenticated(false)
          setCsrf('')
          setSession(null)
          setError('Your sign-in session expired. Sign in again.')
        } else {
          setSession((current) => current ? { ...current, state: 'disconnected' } : current)
          setError(caught instanceof Error ? caught.message : 'Firefox status is unavailable. Reconnect to check the session.')
        }
      } finally {
        statusRefreshInFlight.current = false
      }
    }
    const timer = window.setInterval(() => { void refreshStatus() }, 15_000)
    return () => { mounted = false; window.clearInterval(timer) }
  }, [authenticated, online, session?.id, session?.streamToken])

  useEffect(() => {
    if (!authenticated || !online || !activeSessionId || activeSessionState !== 'ready') {
      setBrowserTabs([])
      setTabsFresh(false)
      setHistory([])
      setBookmarks([])
      const nextStatus = session?.mode === 'private' ? 'private' : 'waiting'
      setHistoryStatus(nextStatus)
      setBookmarksStatus(nextStatus)
      return
    }
    let mounted = true
    const refreshTabs = async () => {
      if (tabsRefreshInFlight.current || document.visibilityState !== 'visible') return
      tabsRefreshInFlight.current = true
      const sessionId = activeSessionId
      try {
        const state = await api<{ tabs: BrowserTab[]; fresh: boolean; history: LibraryEntry[]; bookmarks: LibraryEntry[]; historySupported: boolean; bookmarksSupported: boolean; historyFresh: boolean; bookmarksFresh: boolean; libraryFresh: boolean; librarySuppressed: boolean }>('/api/v1/sessions/current/tabs')
        if (!mounted || sessionRef.current?.id !== sessionId) return
        setBrowserTabs(state.tabs)
        setTabsFresh(state.fresh)
        setHistory(state.history)
        setBookmarks(state.bookmarks)
        setHistoryStatus(state.librarySuppressed ? 'private' : state.historySupported ? state.historyFresh && state.fresh ? 'fresh' : 'stale' : 'unsupported')
        setBookmarksStatus(state.librarySuppressed ? 'private' : state.bookmarksSupported ? state.bookmarksFresh && state.fresh ? 'fresh' : 'stale' : 'unsupported')
      } catch (caught) {
        if (!mounted || sessionRef.current?.id !== sessionId) return
        if (caught instanceof RuntimeApiError && caught.status === 401) {
          setAuthenticated(false)
          setCsrf('')
          setSession(null)
          setBrowserTabs([])
          setHistory([])
          setBookmarks([])
          setHistoryStatus('waiting')
          setBookmarksStatus('waiting')
          setError('Your sign-in session expired. Sign in again.')
        } else {
          setTabsFresh(false)
          setHistory([])
          setBookmarks([])
          setHistoryStatus('stale')
          setBookmarksStatus('stale')
        }
      } finally {
        tabsRefreshInFlight.current = false
      }
    }
    const timer = window.setInterval(() => { void refreshTabs() }, 2_000)
    document.addEventListener('visibilitychange', refreshTabs)
    void refreshTabs()
    return () => {
      mounted = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refreshTabs)
    }
  }, [authenticated, online, activeSessionId, activeSessionState, session?.mode])

  const submit = async (action: () => Promise<void>) => {
    sessionActionVersion.current += 1
    sessionReadVersion.current += 1
    sessionActionInProgress.current = true
    setBusy(true); setError('')
    try { await action() } catch (caught) { setError(caught instanceof Error ? caught.message : 'The request could not be completed') }
    finally { sessionActionInProgress.current = false; setBusy(false) }
  }

  const login = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void submit(async () => {
      const result = await api<{ authenticated: boolean; csrfToken: string }>('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) })
      setAuthenticated(true); setCsrf(result.csrfToken); setPassword('')
      await refreshSession()
    })
  }

  const startSession = async () => {
    setStarting(true)
    await submit(async () => {
      const result = await api<{ session: BrowserSession }>('/api/v1/sessions', { method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: JSON.stringify({ mode }) })
      setSession(result.session); setFrameKey((key) => key + 1)
    })
    setStarting(false)
  }

  const stopSession = () => void submit(async () => {
    await api('/api/v1/sessions/current', { method: 'DELETE', headers: { 'X-CSRF-Token': csrf } })
    setSession(null)
  })

  const reconnect = () => void submit(async () => {
    const result = await api<{ session: BrowserSession }>('/api/v1/sessions/current/reconnect', { method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: '{}' })
    setSession(result.session); setFrameKey((key) => key + 1)
  })

  const navigate = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void submit(async () => {
      await api('/api/v1/sessions/current/navigate', {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrf },
        body: JSON.stringify({ address }),
      })
      setAddress('')
    })
  }

  const dismissBrowserPanel = () => {
    const panel = browserPanel.current
    if (!panel?.open) return
    if (panel.contains(document.activeElement)) panel.querySelector('summary')?.focus()
    panel.open = false
  }

  const browserAction = (action: 'back' | 'forward' | 'reload' | 'stop-loading' | 'new-tab' | 'close-tab' | 'history' | 'bookmarks' | 'bookmark-page') => void submit(async () => {
    await api('/api/v1/sessions/current/browser-action', {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrf },
      body: JSON.stringify({ action }),
    })
    dismissBrowserPanel()
  })

  const openLibraryEntry = (entry: LibraryEntry) => void submit(async () => {
    await api('/api/v1/sessions/current/navigate', {
      method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: JSON.stringify({ address: entry.url }),
    })
    setAddress('')
    dismissBrowserPanel()
  })

  const logout = () => void submit(async () => {
    await api('/api/v1/auth/logout', { method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: '{}' })
    setAuthenticated(false); setCsrf(''); setSession(null)
  })

  const recordActivity = useCallback(() => {
    if (!csrf || Date.now() - lastActivitySent.current < 60_000) return
    lastActivitySent.current = Date.now()
    void api('/api/v1/auth/activity', { method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: '{}' }).catch(() => undefined)
  }, [csrf])

  if (busy && !authenticated) return <main className="loading" aria-live="polite">Checking your Farside session…</main>
  if (!authenticated) return <main className="runtime-auth" data-testid="runtime-login">
    <section className="runtime-auth-card"><a className="runtime-brand" href="/" aria-label="Farside home"><span aria-hidden="true">f</span> Farside</a>
      <h1>Sign in to Farside</h1><p>Your browser session is private to your account.</p>
      <form onSubmit={login}><label>Username<input autoComplete="username" required value={username} onChange={(event) => setUsername(event.target.value)} /></label>
        <label>Password<input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        {error && <p role="alert">{error}</p>}<button className="primary-button" type="submit" disabled={busy}>Sign in</button></form>
    </section>
  </main>

  if (!session) return <main className="runtime-auth" data-testid="runtime-session-start">
    <section className="runtime-auth-card"><header className="runtime-session-header"><a className="runtime-brand" href="/" aria-label="Farside home"><span aria-hidden="true">f</span> Farside</a><button type="button" onClick={() => void logout()} disabled={busy}>Sign out</button></header>
      <h1>Start a browser session</h1>
      <p role="status">{starting ? 'Starting Firefox and checking that content filtering is ready. This may take a moment.' : 'Only one remote browser session can run at a time on this Farside instance.'}</p>
      <label className="runtime-mode">Profile mode<select value={mode} disabled={busy} onChange={(event) => setMode(event.target.value as 'persistent' | 'private')}><option value="persistent">Persistent · keep this account’s browser profile</option><option value="private">Private · erase profile when session ends</option></select></label>
      {error && <p role="alert">{error}</p>}<button className="primary-button" type="button" onClick={startSession} disabled={busy || !online}>Start Firefox</button>
    </section>
  </main>

  const engineState = !online ? 'offline' : session.state === 'ready' ? 'loaded' : session.state === 'disconnected' ? 'disconnected' : 'loading'
  const activeTabs = tabsFresh ? browserTabs.filter((tab) => tab.active) : []
  const currentHost = activeTabs.length === 1 ? tabDestination(activeTabs[0].url) : ''
  return <main className="runtime-shell" data-testid="runtime-browser" data-expanded={expanded}
    onKeyDown={(event) => { if (event.key === 'Escape') restoreControls() }}>
    <header className="runtime-header"><a className="runtime-brand" href="/" aria-label="Farside home"><span aria-hidden="true">f</span> Farside</a>
      <p className="runtime-status" role="status" aria-live="polite" data-testid="runtime-status"><i className={`runtime-status-dot runtime-status-${engineState}`} aria-hidden="true" />
        {engineState === 'loaded' && `Firefox · ${session.mode} profile`}{engineState === 'loading' && 'Connecting to Firefox…'}{engineState === 'offline' && 'Offline · remote browsing is unavailable'}{engineState === 'disconnected' && 'Firefox connection unavailable'}</p>
      <button className="runtime-reconnect" type="button" onClick={reconnect} disabled={!online || busy}>Reconnect</button>
      <button type="button" onClick={stopSession} disabled={busy}>End session</button><button type="button" onClick={() => void logout()} disabled={busy}>Sign out</button>
    </header>
    <form className="runtime-navigation" aria-label="Browser navigation" onSubmit={navigate}>
      <div className="runtime-address-group">
        <label className="sr-only" htmlFor="runtime-address">Website or search</label>
        <input
          id="runtime-address"
          name="address"
          type="text"
          autoComplete="url"
          enterKeyHint="go"
          autoCapitalize="none"
          spellCheck={false}
          placeholder={currentHost || 'Enter a website or search'}
          maxLength={2048}
          value={address}
          onChange={(event) => setAddress(event.target.value)}
          disabled={busy || !online || session.state !== 'ready'}
        />
        <button type="submit" disabled={busy || !online || session.state !== 'ready' || !address.trim()}>Go</button>
        <button type="button" aria-label="Stop loading" title="Stop loading" onClick={() => browserAction('stop-loading')} disabled={busy || !online || session.state !== 'ready'}>
          <Icon name="stop" size={18} />
        </button>
      </div>
      <button type="button" aria-label="Back" title="Back" onClick={() => browserAction('back')} disabled={busy || !online || session.state !== 'ready'}>←</button>
      <button type="button" aria-label="Forward" title="Forward" onClick={() => browserAction('forward')} disabled={busy || !online || session.state !== 'ready'}>→</button>
      <button type="button" aria-label="Reload" title="Reload" onClick={() => browserAction('reload')} disabled={busy || !online || session.state !== 'ready'}>↻</button>
      <button type="button" aria-label="New tab" title="New tab" onClick={() => browserAction('new-tab')} disabled={busy || !online || session.state !== 'ready'}>＋</button>
      <button type="button" aria-label="Close tab" title="Close tab" onClick={() => browserAction('close-tab')} disabled={busy || !online || session.state !== 'ready'}>×</button>
      <details className="runtime-browser-panel" ref={browserPanel} onKeyDown={(event) => {
        if (event.key === 'Escape' && event.currentTarget.open) {
          event.preventDefault()
          dismissBrowserPanel()
        }
      }}>
        <summary>Tabs &amp; library</summary>
        <div className="runtime-browser-panel-content">
          <div className="runtime-library-actions">
            <button type="button" aria-label="History" title="History" onClick={() => browserAction('history')} disabled={busy || !online || session.state !== 'ready'}>Open Firefox history</button>
            <button type="button" aria-label="Bookmarks" title="Bookmarks" onClick={() => browserAction('bookmarks')} disabled={busy || !online || session.state !== 'ready'}>Open Firefox bookmarks</button>
            <button type="button" aria-label="Bookmark page" title="Bookmark page" onClick={() => browserAction('bookmark-page')} disabled={busy || !online || session.state !== 'ready'}>Bookmark page</button>
          </div>
          <section className="runtime-tabs" aria-label="Firefox tabs" data-testid="runtime-tabs">
            <p className="runtime-tabs-status" role="status" aria-live="polite">
              {!tabsFresh && 'Waiting for live Firefox tab state'}
              {tabsFresh && browserTabs.length === 0 && 'No open Firefox tabs'}
              {tabsFresh && browserTabs.length > 0 && `${browserTabs.length} Firefox ${browserTabs.length === 1 ? 'tab' : 'tabs'}`}
            </p>
            {tabsFresh && browserTabs.length > 0 && <ul>
              {browserTabs.slice().sort((left, right) => left.windowId - right.windowId || left.index - right.index).map((tab) => (
                <li key={`${tab.windowId}:${tab.id}`} aria-current={tab.active ? 'page' : undefined}>
                  <span className="runtime-tab-active" aria-hidden="true">{tab.active ? '●' : '○'}</span>
                  <span className="runtime-tab-title">{tab.title || 'Untitled tab'}</span>
                  <span className="runtime-tab-host">{tabDestination(tab.url) || 'Firefox'}</span>
                </li>
              ))}
            </ul>}
          </section>
          <section className="runtime-libraries" aria-label="Firefox history and bookmarks" data-testid="runtime-libraries">
            <div><h2>Recent history</h2><p role="status" aria-live="polite">{historyStatus === 'private' ? 'Hidden for private sessions.' : historyStatus === 'waiting' ? 'Waiting for Firefox history.' : historyStatus === 'stale' ? 'Temporarily unavailable.' : historyStatus === 'unsupported' ? 'Not available in this runtime.' : 'Current.'}</p>{historyStatus === 'fresh' && (history.length ? <ul>{history.map((entry, index) => <li key={`history-${index}`}><button type="button" onClick={() => openLibraryEntry(entry)} disabled={busy || !online}>{entry.title && entry.title !== entry.url ? entry.title : 'Untitled page'}</button></li>)}</ul> : <p>No saved history.</p>)}</div>
            <div><h2>Bookmarks</h2><p role="status" aria-live="polite">{bookmarksStatus === 'private' ? 'Hidden for private sessions.' : bookmarksStatus === 'waiting' ? 'Waiting for Firefox bookmarks.' : bookmarksStatus === 'stale' ? 'Temporarily unavailable.' : bookmarksStatus === 'unsupported' ? 'Not available in this runtime.' : 'Current.'}</p>{bookmarksStatus === 'fresh' && (bookmarks.length ? <ul>{bookmarks.map((entry, index) => <li key={`bookmark-${index}`}><button type="button" onClick={() => openLibraryEntry(entry)} disabled={busy || !online}>{entry.title && entry.title !== entry.url ? entry.title : 'Untitled page'}</button></li>)}</ul> : <p>No saved bookmarks.</p>)}</div>
          </section>
        </div>
      </details>
    </form>
    <section className="runtime-viewport" aria-label="Remote Firefox browser">
      {online && session.state === 'ready' ? <FirefoxVideo key={`${session.id}:${frameKey}`} token={session.streamToken} recordActivity={recordActivity}
        expanded={expanded} toggleExpanded={() => setExpandedView((current) => !current)} restoreControls={restoreControls}
        audioEnabled={audioEnabled} volume={volume} setAudioEnabled={setAudioEnabled} setVolume={setVolume} /> :
        <div className="runtime-offline" data-testid="runtime-offline" role="status"><h1>{!online ? 'Remote browser unavailable' : session.state === 'disconnected' ? 'Firefox connection unavailable' : 'Starting Firefox session'}</h1><p>{!online ? 'Reconnect to the network to continue.' : session.state === 'disconnected' ? 'Farside cannot confirm the browser worker. Reconnect to check whether the session can be restored.' : 'Your profile is isolated to this account. This page will connect when the session is ready.'}</p></div>}
    </section>
    {error && <p className="runtime-error" role="alert">{error}</p>}
  </main>
}
