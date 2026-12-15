import { expect, test } from '@playwright/test'
import {
  addressInput,
  clickControl,
  control,
  fixtureContent,
  localFixtureAddresses,
  openDemo,
} from './helpers'

test.describe('Farside local browser shell', () => {
  test('opens only bundled fixtures and keeps external navigation local', async ({ page }) => {
    const externalRequests: string[] = []
    page.on('request', (request) => {
      const url = new URL(request.url())
      if (url.origin !== 'http://127.0.0.1:5174') externalRequests.push(request.url())
    })

    await openDemo(page)
    const address = await addressInput(page)
    await address.fill(localFixtureAddresses[0])
    await address.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)

    await address.fill('https://example.com/private-page')
    await address.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)
    expect(externalRequests).toEqual([])
    await expect(page).toHaveURL(/127\.0\.0\.1:5174/)
  })

  test('submits the toolbar address with Go after pointer blur and keyboard focus change', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('docs.farside.test')
    const go = page.locator('.browser-toolbar .go-button')
    await expect(go).toBeEnabled()
    await go.click()
    await expect(await fixtureContent(page)).toContainText(/Farside docs/i)

    await clickControl(page, 'new-tab', /new tab/i)
    const nextAddress = await addressInput(page)
    await nextAddress.fill('media.farside.test')
    await nextAddress.press('Tab')
    await expect(page.locator('.browser-toolbar .go-button')).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/Media room/i)
  })

  test('supports back, forward, reload, tab creation, selection, and close', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)

    await address.fill('docs.farside.test')
    await address.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)
    await address.fill('media.farside.test')
    await address.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/media/i)

    await clickControl(page, 'back-button', /back/i)
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)
    await clickControl(page, 'forward-button', /forward/i)
    await expect(await fixtureContent(page)).toContainText(/media/i)
    await clickControl(page, 'reload-button', /reload|refresh/i)
    await expect(await fixtureContent(page)).toContainText(/media/i)

    const tabCount = page.getByTestId('browser-tab')
    const before = await tabCount.count()
    await clickControl(page, 'new-tab', /new tab|add tab/i)
    await expect(tabCount).toHaveCount(before + 1)
    await page.getByRole('button', { name: /select tab new tab/i }).click()
    await expect(page.getByText(/new tab|start browsing/i).first()).toBeVisible()
    await clickControl(page, 'close-tab', /close/i)
    await expect(tabCount).toHaveCount(before)
  })

  test('searches and clears normal bookmarks and history', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('docs.farside.test')
    await address.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)
    const bookmarkToggle = page.getByTestId('bookmark-toggle')
    if ((await bookmarkToggle.getAttribute('aria-label'))?.startsWith('Remove')) await bookmarkToggle.click()
    await expect(bookmarkToggle).toHaveAttribute('aria-label', /save bookmark/i)
    await bookmarkToggle.click()
    await expect(bookmarkToggle).toHaveAttribute('aria-label', /remove bookmark/i)

    await clickControl(page, 'bookmarks-nav', /bookmark|saved/i)
    const bookmarkList = page.getByTestId('bookmark-list')
    await expect(bookmarkList).toContainText('docs.farside.test')
    const bookmarkSearch = await control(page, 'bookmark-search', 'textbox', /search bookmarks|filter bookmarks/i)
    await bookmarkSearch.fill('docs')
    await expect(bookmarkList).toContainText('docs.farside.test')
    await bookmarkSearch.fill('missing')
    await expect(bookmarkList).not.toContainText('docs.farside.test')
    await bookmarkSearch.fill('docs')
    await clickControl(page, 'remove-bookmark', /remove|delete/i)
    await expect(bookmarkList).not.toContainText('docs.farside.test')

    await clickControl(page, 'history-nav', /history/i)
    const historyList = page.getByTestId('history-list')
    await expect(historyList).toContainText('docs.farside.test')
    const historySearch = await control(page, 'history-search', 'textbox', /search history|filter history/i)
    await historySearch.fill('docs')
    await expect(historyList).toContainText('docs.farside.test')
    await clickControl(page, 'clear-history', /clear history/i)
    await expect(historyList).not.toContainText('docs.farside.test')
  })

  test('keeps private browsing separate and clears it on end', async ({ page }) => {
    await openDemo(page)
    await clickControl(page, 'private-toggle', /private/i)
    await expect(page.getByTestId('private-indicator')).toBeVisible()

    const privateAddress = await addressInput(page)
    await privateAddress.fill('media.farside.test')
    await privateAddress.press('Enter')
    await expect(await fixtureContent(page)).toContainText(/media/i)
    await clickControl(page, 'history-nav', /history/i)
    await expect(page.getByTestId('history-list')).not.toContainText('media.farside.test')

    await clickControl(page, 'end-private', /end private|leave private|close private/i)
    await expect(page.getByTestId('private-indicator')).toBeHidden()
    await clickControl(page, 'history-nav', /history/i)
    await expect(page.getByTestId('history-list')).not.toContainText('media.farside.test')
    await expect(page.getByText(/private.*cleared|private.*discarded|no private/i).first()).toBeVisible()
  })

  test('requires explicit local decisions for popup and redirect fixtures', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('popup.farside.test')
    await address.press('Enter')
    await expect(page.getByTestId('popup-notice')).toContainText(/blocked|review/i)
    await clickControl(page, 'deny-popup', /deny|block/i)
    await expect(page.getByTestId('popup-notice')).toBeHidden()

    await address.fill('redirect.farside.test')
    await address.press('Enter')
    await expect(page.getByTestId('redirect-notice')).toContainText(/blocked|review/i)
    await clickControl(page, 'deny-redirect', /deny|block/i)
    await expect(page.getByTestId('redirect-notice')).toBeHidden()

    await address.fill('redirect.farside.test')
    await address.press('Enter')
    await clickControl(page, 'approve-redirect', /approve|allow/i)
    await expect(await fixtureContent(page)).toContainText(/status|destination|redirect/i)
    await expect(page).toHaveURL(/127\.0\.0\.1:5174/)

    await address.fill('popup.farside.test')
    await address.press('Enter')
    await clickControl(page, 'approve-popup', /approve|allow/i)
    await expect(await fixtureContent(page)).toContainText(/docs|documentation/i)
    await expect(page.getByTestId('popup-decision')).toBeHidden()
  })

  test('invalidates popup and redirect approval when a new tab becomes active', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)

    for (const request of ['popup', 'redirect'] as const) {
      await address.fill('docs.farside.test')
      await address.press('Enter')
      await expect(await fixtureContent(page)).toContainText(/Farside docs/i)
      await page.getByTestId(`${request}-request`).click()
      await expect(page.getByTestId(`${request}-decision`)).toBeVisible()
      await clickControl(page, 'new-tab', /new tab/i)
      await expect(page.getByTestId(`${request}-decision`)).toBeHidden()
      await expect(page.getByText(/New tab|start browsing/i).first()).toBeVisible()
    }
  })

  test('invalidates a popup decision after profile, tab, or session changes', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('popup.farside.test')
    await address.press('Enter')
    await clickControl(page, 'popup-decision', /popup|request/i)

    await clickControl(page, 'profile-menu', /profile|account/i)
    await page.getByTestId('switch-profile').selectOption('family')
    await expect(page.getByTestId('profile-menu')).toContainText(/family demo/i)
    await expect(page.getByTestId('popup-decision')).toBeHidden()

    const profileMenu = page.getByTestId('profile-menu')
    if ((await profileMenu.getAttribute('aria-expanded')) !== 'true') await profileMenu.click()
    await expect(page.getByTestId('end-session')).toBeVisible()
    await page.getByTestId('end-session').click()
    await expect(page.getByText(/signed out|session ended|locked|unavailable/i).first()).toBeVisible()
  })

  test('expires a pending redirect with the demo session and rejects the stale approval', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('redirect.farside.test')
    await address.press('Enter')
    await clickControl(page, 'redirect-decision', /redirect|request/i)
    await clickControl(page, 'settings-nav', /settings/i)
    await page.getByTestId('session-scenario').selectOption('expired')
    await expect(page.getByTestId('session-status')).toContainText(/expired/i)
    await expect(page.getByTestId('redirect-decision')).toBeHidden()
    await expect(page.getByText(/expired|stale|no longer valid/i).first()).toBeVisible()
  })

  test('exposes profile and session states with truthful limitations', async ({ page }) => {
    await openDemo(page)
    await clickControl(page, 'profile-menu', /profile|account/i)
    await expect(page.getByText(/demo profile|real authentication|unavailable|simulated/i).first()).toBeVisible()

    await page.getByTestId('lock-session').click()
    await expect(page.getByTestId('settings-panel')).toBeVisible()
    await expect(page.getByText(/demo session locked/i)).toBeVisible()
    await expect(page.getByTestId('session-status')).toContainText(/locked/i)

    await page.getByRole('button', { name: /unlock demo/i }).click()
    await expect(page.getByTestId('session-status')).toContainText(/ready|simulated/i)
    await clickControl(page, 'settings-nav', /settings/i)
    await page.getByTestId('session-scenario').selectOption('expired')
    await expect(page.getByTestId('session-status')).toContainText(/expired/i)
    await expect(page.getByText(/remote session|unavailable|simulated/i).first()).toBeVisible()
  })

  test('keeps control labels explicit about simulated and unavailable capabilities', async ({ page }) => {
    await openDemo(page)
    await clickControl(page, 'settings-nav', /settings/i)
    await expect(page.getByTestId('settings-panel')).toBeVisible()
    await expect(page.getByRole('switch', { name: /keyboard control.*simulated/i })).toBeVisible()
    await expect(page.getByRole('switch', { name: /audio control.*simulated/i })).toBeVisible()
    await expect(page.getByRole('combobox', { name: /quality control.*simulated/i })).toBeVisible()
    await expect(page.getByRole('combobox', { name: /viewport control.*simulated/i })).toBeVisible()
    await expect(page.getByText(/no.*Firefox|no.*uBlock|not.*remote|unavailable/i).first()).toBeVisible()

    await clickControl(page, 'keyboard-control', /keyboard/i)
    await clickControl(page, 'audio-control', /audio|mute/i)
    await page.getByTestId('quality-control').selectOption('720p')
    await expect(page.getByTestId('quality-control')).toHaveValue('720p')
    await page.getByTestId('viewport-control').selectOption('desktop')
    await expect(page.getByTestId('browser-demo')).toHaveAttribute('data-viewport', 'desktop')
  })

  test('clears address and keyboard buffers on private end, expiry, sign-out, and profile change', async ({ page }) => {
    await openDemo(page)
    const address = await addressInput(page)
    await address.fill('draft.farside.test')
    await clickControl(page, 'private-toggle', /private/i)
    await expect(address).toHaveValue('')

    await clickControl(page, 'settings-nav', /settings/i)
    await clickControl(page, 'keyboard-control', /keyboard/i)
    const keyboard = page.getByLabel('Local keyboard buffer')
    await keyboard.fill('private draft')
    await clickControl(page, 'end-private', /end private/i)
    await clickControl(page, 'settings-nav', /settings/i)
    await clickControl(page, 'keyboard-control', /keyboard/i)
    await expect(keyboard).toHaveValue('')

    await keyboard.fill('expiry draft')
    await address.fill('unsubmitted address')
    await page.getByTestId('session-scenario').selectOption('expired')
    await expect(keyboard).toHaveValue('')
    await expect(address).toHaveValue('')

    await keyboard.fill('sign-out draft')
    await address.fill('another address')
    await clickControl(page, 'profile-menu', /profile|account/i)
    await page.getByTestId('sign-out').click()
    await expect(keyboard).toHaveValue('')
    await expect(address).toHaveValue('')

    await clickControl(page, 'profile-menu', /profile|account/i)
    await page.getByTestId('switch-profile').selectOption('family')
    await clickControl(page, 'settings-nav', /settings/i)
    await clickControl(page, 'keyboard-control', /keyboard/i)
    const familyKeyboard = page.getByLabel('Local keyboard buffer')
    await expect(familyKeyboard).toHaveValue('')

    await familyKeyboard.fill('profile-change draft')
    await address.fill('profile-change address')
    await clickControl(page, 'profile-menu', /profile|account/i)
    await page.getByTestId('switch-profile').selectOption('owner')
    await clickControl(page, 'settings-nav', /settings/i)
    const ownerKeyboard = page.getByLabel('Local keyboard buffer')
    if (!(await ownerKeyboard.isVisible())) await clickControl(page, 'keyboard-control', /keyboard/i)
    await expect(ownerKeyboard).toHaveValue('')
    await expect(address).toHaveValue('')

    await ownerKeyboard.fill('end-session draft')
    await address.fill('end-session address')
    await clickControl(page, 'profile-menu', /profile|account/i)
    await page.getByTestId('end-session').click()
    await expect(ownerKeyboard).toHaveValue('')
    await expect(address).toHaveValue('')
  })
})
