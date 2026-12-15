import type { BrowserProfile, BrowserSettings, BrowserTab, FixtureId, SessionState } from './types'

const defaultSettings: BrowserSettings = {
  keyboardOpen: false,
  muted: true,
  quality: 'auto',
  viewport: 'phone',
  touch: 'simulated',
}

export const makeHomeTab = (id: string): BrowserTab => ({
  id,
  title: 'New tab',
  url: '',
  fixture: 'home',
  historyStack: [{ url: '', title: 'New tab', fixture: 'home' }],
  historyIndex: 0,
})

export const BROWSER_PROFILES: BrowserProfile[] = [
  {
    id: 'owner',
    name: 'Owner demo',
    initials: 'OW',
    accent: 'violet',
    authState: 'signed-in',
    tabs: [makeHomeTab('owner-home')],
    activeTabId: 'owner-home',
    history: ['docs.farside.test', 'status.farside.test'],
    bookmarks: ['docs.farside.test', 'status.farside.test'],
    settings: { ...defaultSettings },
  },
  {
    id: 'family',
    name: 'Family demo',
    initials: 'FM',
    accent: 'blue',
    authState: 'signed-in',
    tabs: [makeHomeTab('family-home')],
    activeTabId: 'family-home',
    history: ['media.farside.test'],
    bookmarks: ['media.farside.test'],
    settings: { ...defaultSettings, viewport: 'tablet' },
  },
]

export const FIXTURE_META: Record<string, { title: string; fixture: FixtureId }> = {
  'docs.farside.test': { title: 'Farside docs', fixture: 'docs' },
  'media.farside.test': { title: 'Media room', fixture: 'media' },
  'status.farside.test': { title: 'Session status', fixture: 'status' },
}

export const REQUEST_FIXTURES = {
  popup: {
    source: 'popup.farside.test',
    target: 'docs.farside.test',
    message: 'This fixture requested a new tab. It is blocked until you choose.',
  },
  redirect: {
    source: 'redirect.farside.test',
    target: 'status.farside.test',
    message: 'This fixture requested a top-level redirect. It is blocked until you choose.',
  },
} as const

export const INITIAL_SESSION: SessionState = {
  id: 'demo-session-owner',
  status: 'ready',
  label: 'Ready · simulated',
  detail: 'Local fixture transport only. No remote browser is connected.',
  reconnects: 0,
}

export const SESSION_SCENARIOS: Record<SessionState['status'], SessionState> = {
  connecting: { id: 'demo-session-owner', status: 'connecting', label: 'Connecting', detail: 'Preparing a local session fixture.', reconnects: 0 },
  ready: INITIAL_SESSION,
  reconnecting: { id: 'demo-session-owner', status: 'reconnecting', label: 'Reconnecting', detail: 'A local reconnect simulation is in progress.', reconnects: 1 },
  paused: { id: 'demo-session-owner', status: 'paused', label: 'Session paused', detail: 'The simulated transport is paused and has no remote events.', reconnects: 1 },
  expired: { id: 'demo-session-owner', status: 'expired', label: 'Session expired', detail: 'The demo session ended; private state is cleared.', reconnects: 0 },
  capacity: { id: 'demo-session-owner', status: 'capacity', label: 'Capacity reached', detail: 'The local fixture is at its demonstration capacity.', reconnects: 0 },
  error: { id: 'demo-session-owner', status: 'error', label: 'Session error', detail: 'The local fixture reported a recoverable error.', reconnects: 0 },
  unavailable: { id: 'demo-session-owner', status: 'unavailable', label: 'Unavailable', detail: 'Production has no configured browser session service.', reconnects: 0 },
}
