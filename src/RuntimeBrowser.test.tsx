// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RuntimeBrowser } from './RuntimeBrowser'

const session = (streamToken: string, mode: 'persistent' | 'private' = 'persistent') => ({
  id: 'a'.repeat(32), mode, state: 'ready',
  expiresAt: '2030-01-01T00:00:00+00:00', streamToken,
})

describe('RuntimeBrowser foreground recovery', () => {
  let root: Root
  let container: HTMLDivElement
  let currentCalls: number
  let browserActions: Array<{ action: string; csrf: string | null }>
  let deferNextCurrent: boolean
  let malformedCurrentResponse: boolean
  let resolvePendingCurrent: ((response: Response) => void) | null
  let currentResponse: (call: number) => { status: number; body: unknown }
  let tabState: { tabs: Array<{ id: number; windowId: number; index: number; active: boolean; title: string; url: string }>; fresh: boolean; history: Array<{ title: string; url: string }>; bookmarks: Array<{ title: string; url: string }>; historySupported: boolean; bookmarksSupported: boolean; historyFresh: boolean; bookmarksFresh: boolean; libraryFresh: boolean; librarySuppressed: boolean }

  beforeEach(() => {
    Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true })
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true })
    currentCalls = 0
    browserActions = []
    deferNextCurrent = false
    malformedCurrentResponse = false
    resolvePendingCurrent = null
    currentResponse = (call) => ({ status: 200, body: { session: session(call === 1 ? 'old-token' : 'new-token') } })
    tabState = { tabs: [], fresh: false, history: [], bookmarks: [], historySupported: false, bookmarksSupported: false, historyFresh: false, bookmarksFresh: false, libraryFresh: false, librarySuppressed: false }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input)
      const method = init?.method ?? 'GET'
      if (path === '/api/v1/auth/session') return jsonResponse(200, { authenticated: true, csrfToken: 'csrf' })
      if (path === '/api/v1/auth/logout' && method === 'POST') return jsonResponse(200, { authenticated: false })
      if (path === '/api/v1/sessions/current') {
        if (method === 'DELETE') return jsonResponse(200, { session: null })
        currentCalls += 1
        if (deferNextCurrent) {
          deferNextCurrent = false
          return new Promise<Response>((resolve) => { resolvePendingCurrent = resolve })
        }
        const result = currentResponse(currentCalls)
        if (malformedCurrentResponse) return unreadableJsonResponse(result.status)
        return jsonResponse(result.status, result.body)
      }
      if (path === '/api/v1/sessions/current/tabs') return jsonResponse(200, tabState)
      if (path === '/api/v1/sessions/current/browser-action' && method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { action: string }
        const headers = new Headers(init?.headers)
        browserActions.push({ action: body.action, csrf: headers.get('X-CSRF-Token') })
        return jsonResponse(200, { performed: true, action: body.action })
      }
      throw new Error(`Unexpected request: ${path}`)
    }))
    container = document.createElement('div')
    document.body.append(container)
    root = createRoot(container)
  })

  afterEach(async () => {
    await act(async () => root.unmount())
    container.remove()
    vi.unstubAllGlobals()
  })

  it('fetches a fresh stream token and reloads the engine when the app returns to foreground', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    expect(container.querySelector<HTMLIFrameElement>('[data-testid="engine-frame"]')?.src).toContain('#token=old-token')

    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
    })

    expect(currentCalls).toBe(2)
    expect(container.querySelector<HTMLIFrameElement>('[data-testid="engine-frame"]')?.src).toContain('#token=new-token')
  })

  it('sends browser controls to the authenticated browser action API', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    for (const action of ['Back', 'Forward', 'Reload', 'Stop loading', 'New tab', 'Close tab', 'History', 'Bookmarks', 'Bookmark page']) {
      await act(async () => {
        container.querySelector<HTMLButtonElement>(`button[aria-label="${action}"]`)!.click()
        await flush()
      })
    }
    expect(browserActions).toEqual([
      { action: 'back', csrf: 'csrf' },
      { action: 'forward', csrf: 'csrf' },
      { action: 'reload', csrf: 'csrf' },
      { action: 'stop-loading', csrf: 'csrf' },
      { action: 'new-tab', csrf: 'csrf' },
      { action: 'close-tab', csrf: 'csrf' },
      { action: 'history', csrf: 'csrf' },
      { action: 'bookmarks', csrf: 'csrf' },
      { action: 'bookmark-page', csrf: 'csrf' },
    ])
  })

  it('renders authoritative Firefox tabs without exposing full query strings in the tab strip', async () => {
    tabState = {
      tabs: [{ id: 7, windowId: 1, index: 0, active: true, title: 'Research notes',
        url: 'https://example.org/private?q=secret-token' }],
      fresh: true,
      history: [], bookmarks: [], historySupported: false, bookmarksSupported: false, historyFresh: false, bookmarksFresh: false, libraryFresh: false, librarySuppressed: false,
    }
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })

    const tabs = container.querySelector('[data-testid="runtime-tabs"]')!
    expect(tabs.textContent).toContain('1 Firefox tab')
    expect(tabs.textContent).toContain('Research notes')
    expect(tabs.textContent).toContain('example.org')
    expect(tabs.textContent).not.toContain('secret-token')
    expect(tabs.querySelector('[aria-current="page"]')).not.toBeNull()
  })

  it('renders Firefox-owned history and bookmarks and suppresses the library for private sessions', async () => {
    tabState = { tabs: [], fresh: true, history: [{ title: 'Visited page', url: 'https://example.org/path' }],
      bookmarks: [{ title: 'Saved page', url: 'https://example.net/' }], historySupported: true, bookmarksSupported: true, historyFresh: true, bookmarksFresh: true, libraryFresh: true, librarySuppressed: false }
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    expect(container.querySelector('[data-testid="runtime-libraries"]')?.textContent).toContain('Visited page')
    expect(container.querySelector('[data-testid="runtime-libraries"]')?.textContent).toContain('Saved page')
    expect(container.querySelector('[data-testid="runtime-libraries"]')?.textContent).toContain('Current.')
  })

  it('does not display sensitive URLs when Firefox has no library title', async () => {
    const historyUrl = 'https://example.org/reset?token=history-secret#account'
    const bookmarkUrl = 'https://example.net/recover?token=bookmark-secret#account'
    tabState = { tabs: [], fresh: true,
      history: [{ title: historyUrl, url: historyUrl }],
      bookmarks: [{ title: '', url: bookmarkUrl }],
      historySupported: true, bookmarksSupported: true, historyFresh: true,
      bookmarksFresh: true, libraryFresh: true, librarySuppressed: false }
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })

    const libraries = container.querySelector('[data-testid="runtime-libraries"]')!
    expect(libraries.textContent).toContain('Untitled page')
    expect(libraries.textContent).not.toContain('history-secret')
    expect(libraries.textContent).not.toContain('bookmark-secret')
    expect(libraries.textContent).not.toContain('/reset')
    expect(libraries.textContent).not.toContain('/recover')
  })

  it('states that the library is suppressed in private mode', async () => {
    currentResponse = () => ({ status: 200, body: { session: session('private-token', 'private') } })
    tabState = { tabs: [], fresh: true, history: [], bookmarks: [], historySupported: false, bookmarksSupported: false, historyFresh: false, bookmarksFresh: false, libraryFresh: false, librarySuppressed: true }
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    expect(container.querySelector('[data-testid="runtime-libraries"]')?.textContent).toContain('Hidden for private sessions.')
    expect(container.querySelector('[data-testid="runtime-libraries"]')?.textContent).not.toContain('Visited page')
  })

  it('shows supported history while accurately marking unsupported bookmarks', async () => {
    tabState = { tabs: [], fresh: true, history: [{ title: 'Visited page', url: 'https://example.org/' }], bookmarks: [],
      historySupported: true, bookmarksSupported: false, historyFresh: true, bookmarksFresh: false, libraryFresh: true, librarySuppressed: false }
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    const libraries = container.querySelector('[data-testid="runtime-libraries"]')!
    expect(libraries.textContent).toContain('Visited page')
    expect(libraries.textContent).toContain('Not available in this runtime.')
    expect(libraries.textContent).not.toContain('No saved bookmarks.')
  })

  it('returns to sign-in when the session expires while the app is backgrounded', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    currentResponse = () => ({ status: 401, body: { error: { message: 'Sign in to continue' } } })

    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
    })

    expect(container.querySelector('[data-testid="runtime-login"]')).not.toBeNull()
    expect(container.textContent).toContain('Your sign-in session expired. Sign in again.')
  })

  it('refreshes the session token when network connectivity returns', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false })
    await act(async () => { window.dispatchEvent(new Event('offline')) })
    currentResponse = () => ({ status: 200, body: { session: session('network-restored-token') } })

    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true })
    await act(async () => { window.dispatchEvent(new Event('online')); await flush() })

    expect(currentCalls).toBe(2)
    expect(container.querySelector<HTMLIFrameElement>('[data-testid="engine-frame"]')?.src).toContain('#token=network-restored-token')
  })

  it('discards a foreground response that arrives after ending the browser session', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    deferNextCurrent = true
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); await flush() })
    expect(resolvePendingCurrent).not.toBeNull()

    await act(async () => {
      Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'End session')!.click()
      await flush()
    })
    expect(container.querySelector('[data-testid="runtime-session-start"]')).not.toBeNull()

    await act(async () => { resolvePendingCurrent!(jsonResponse(200, { session: session('stale-token') })); await flush() })
    expect(container.querySelector('[data-testid="runtime-session-start"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="engine-frame"]')).toBeNull()
  })

  it('clears typed browsing text when the browser session ends', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    const address = container.querySelector<HTMLInputElement>('#runtime-address')!
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(address, 'https://example.org/private?token=secret')
      address.dispatchEvent(new Event('input', { bubbles: true }))
    })
    expect(address.value).toBe('https://example.org/private?token=secret')

    await act(async () => {
      Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'End session')!.click()
      await flush()
    })

    await act(async () => {
      currentResponse = () => ({ status: 200, body: { session: session('new-session-token') } })
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
    })
    expect(container.querySelector<HTMLInputElement>('#runtime-address')?.value).toBe('')
  })

  it('clears browsing text when signing out', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    const address = container.querySelector<HTMLInputElement>('#runtime-address')!
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
      setter.call(address, 'https://example.org/private?token=logout-secret')
      address.dispatchEvent(new Event('input', { bubbles: true }))
    })

    await act(async () => {
      Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'Sign out')!.click()
      await flush()
    })

    expect(container.querySelector('[data-testid="runtime-login"]')).not.toBeNull()
    expect(container.textContent).not.toContain('logout-secret')
  })

  it('reports a lost browser worker during passive status refresh and offers reconnect', async () => {
    vi.useFakeTimers()
    await act(async () => {
      root.render(<RuntimeBrowser />)
      for (let i = 0; i < 8; i += 1) await Promise.resolve()
    })
    currentResponse = () => ({ status: 503, body: { error: { message: 'Browser session worker is unavailable' } } })

    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })

    expect(container.textContent).toContain('Firefox connection unavailable')
    expect(container.textContent).toContain('Browser session worker is unavailable')
    expect(container.querySelector('[data-testid="engine-frame"]')).toBeNull()
    expect(Array.from(container.querySelectorAll('button')).some((button) => button.textContent === 'Reconnect' && !button.disabled)).toBe(true)
    vi.useRealTimers()
  })

  it('shows a safe service error when the gateway returns non-JSON during status refresh', async () => {
    await act(async () => { root.render(<RuntimeBrowser />); await flush() })
    malformedCurrentResponse = true
    currentResponse = () => ({ status: 502, body: {} })

    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'))
      await flush()
    })

    expect(container.textContent).toContain('Farside returned an invalid response. Try again.')
    expect(container.textContent).not.toContain('Unexpected token')
    expect(container.querySelector('[data-testid="engine-frame"]')).not.toBeNull()
  })

  it('ignores an older foreground response after a newer poll reports no session', async () => {
    vi.useFakeTimers()
    await act(async () => {
      root.render(<RuntimeBrowser />)
      for (let i = 0; i < 8; i += 1) await Promise.resolve()
    })
    deferNextCurrent = true
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(resolvePendingCurrent).not.toBeNull()
    currentResponse = () => ({ status: 200, body: { session: null } })

    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(container.querySelector('[data-testid="runtime-session-start"]')).not.toBeNull()
    await act(async () => { resolvePendingCurrent!(jsonResponse(200, { session: session('stale-token') })); await Promise.resolve() })

    expect(container.querySelector('[data-testid="runtime-session-start"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="engine-frame"]')).toBeNull()
    vi.useRealTimers()
  })
})

function jsonResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response
}

function unreadableJsonResponse(status: number): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => { throw new SyntaxError('Unexpected token < in JSON') },
  } as unknown as Response
}

async function flush() {
  await new Promise((resolve) => setTimeout(resolve, 0))
}
