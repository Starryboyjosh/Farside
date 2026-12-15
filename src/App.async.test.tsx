// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BROWSER_PROFILES, INITIAL_SESSION, makeHomeTab } from './fixtures'
import type { BrowserSnapshot } from './types'

const adapter = vi.hoisted(() => ({
  getSnapshot: vi.fn(),
  navigate: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  reload: vi.fn(),
  newTab: vi.fn(),
  closeTab: vi.fn(),
  selectTab: vi.fn(),
  toggleBookmark: vi.fn(),
  clearHistory: vi.fn(),
  clearBookmarks: vi.fn(),
  setControl: vi.fn(),
  setSessionStatus: vi.fn(),
  reconnectSession: vi.fn(),
  setAuthState: vi.fn(),
  endPrivateSession: vi.fn(),
  resolveRequest: vi.fn(),
  requestPopup: vi.fn(),
  requestRedirect: vi.fn(),
}))

vi.mock('./adapters/browserAdapter', () => ({ demoBrowserAdapter: adapter }))

const makeSnapshot = (privateMode = false): BrowserSnapshot => {
  const profile = structuredClone(BROWSER_PROFILES[0])
  if (privateMode) {
    profile.tabs = [makeHomeTab('owner-private-test')]
    profile.activeTabId = 'owner-private-test'
  }
  return {
    profile,
    strictProtection: true,
    privateMode,
    popupNotice: null,
    notice: null,
    pendingRequest: null,
    session: structuredClone(INITIAL_SESSION),
    transport: 'simulated',
  }
}

describe('App async transitions', () => {
  let root: Root
  let container: HTMLDivElement

  beforeEach(() => {
    Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true })
    container = document.createElement('div')
    document.body.append(container)
    root = createRoot(container)
    adapter.getSnapshot.mockImplementation((_profileId: string, privateMode = false) => Promise.resolve(makeSnapshot(privateMode)))
    for (const method of ['back', 'forward', 'reload', 'newTab', 'closeTab', 'selectTab', 'toggleBookmark', 'clearHistory', 'clearBookmarks', 'setControl', 'setSessionStatus', 'reconnectSession', 'setAuthState', 'endPrivateSession']) {
      adapter[method as keyof typeof adapter].mockImplementation(() => Promise.resolve(makeSnapshot()))
    }
  })

  afterEach(async () => {
    await act(async () => root.unmount())
    container.remove()
    vi.clearAllMocks()
  })

  it('releases busy state on private-mode switch and ignores the superseded navigation result', async () => {
    let resolveNavigation!: (result: { ok: true; snapshot: BrowserSnapshot }) => void
    adapter.navigate.mockImplementation(() => new Promise((resolve) => { resolveNavigation = resolve }))

    const { default: App } = await import('./App')
    await act(async () => {
      root.render(<App />)
      await Promise.resolve()
    })

    const address = container.querySelector<HTMLInputElement>('#browser-address')!
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    await act(async () => {
      address.focus()
      setter.call(address, 'docs.farside.test')
      address.dispatchEvent(new Event('input', { bubbles: true }))
    })

    const go = Array.from(container.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent?.trim() === 'Go')!
    await act(async () => go.click())
    expect(go.disabled).toBe(true)

    const privateToggle = container.querySelector<HTMLButtonElement>('[data-testid="private-toggle"]')!
    await act(async () => {
      privateToggle.click()
      await Promise.resolve()
    })
    expect(container.querySelector('[data-testid="private-indicator"]')).not.toBeNull()
    expect(go.disabled).toBe(false)

    await act(async () => {
      resolveNavigation({ ok: true, snapshot: makeSnapshot(false) })
      await Promise.resolve()
    })
    expect(container.querySelector('[data-testid="private-indicator"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="fixture-content"]')).toBeNull()
    expect(go.disabled).toBe(false)
  })
})
