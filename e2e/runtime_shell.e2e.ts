import { expect, test } from '@playwright/test'

const activeSession = {
  id: 'a'.repeat(32),
  mode: 'persistent',
  state: 'ready',
  expiresAt: '2030-01-01T00:00:00+00:00',
  streamToken: 'b'.repeat(43),
}

test('production login respects safe-area and narrow viewport bounds', async ({ page }) => {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ authenticated: false }),
  }))
  await page.goto('/')

  const login = page.getByTestId('runtime-login')
  await expect(login).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  const stylesheetRules = await page.evaluate(() => Array.from(document.styleSheets)
    .flatMap((sheet) => Array.from(sheet.cssRules))
    .map((rule) => rule.cssText)
    .join('\n'))
  expect(stylesheetRules).toContain('safe-area-inset-top')
  expect(stylesheetRules).toContain('safe-area-inset-bottom')
})

test('reports Firefox startup while the session request is pending and allows retry on failure', async ({ page }) => {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({
    json: { authenticated: true, csrfToken: 'csrf-test' },
  }))
  await page.route('**/api/v1/sessions/current', (route) => route.fulfill({ json: { session: null } }))
  let finishStartup!: () => void
  const startup = new Promise<void>((resolve) => { finishStartup = resolve })
  await page.route('**/api/v1/sessions', async (route) => {
    await startup
    await route.fulfill({ status: 503, json: { error: { message: 'Firefox could not start' } } })
  })

  await page.goto('/')
  const start = page.getByRole('button', { name: 'Start Firefox' })
  await start.click()
  await expect(page.getByRole('status')).toContainText('Starting Firefox')
  await expect(start).toBeDisabled()
  await expect(page.getByLabel('Profile mode')).toBeDisabled()
  finishStartup()
  await expect(page.getByRole('alert')).toHaveText('Firefox could not start')
  await expect(start).toBeEnabled()
  await expect(page.getByLabel('Profile mode')).toBeEnabled()
})

test('reports a delayed first video frame and clears the message after reconnect', async ({ page }) => {
  await page.clock.install()
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({
    json: { authenticated: true, csrfToken: 'csrf-test' },
  }))
  await page.route('**/api/v1/sessions/current', (route) => route.fulfill({ json: { session: activeSession } }))
  await page.route('**/api/v1/sessions/current/reconnect', (route) => route.fulfill({
    json: { session: { ...activeSession, streamToken: 'c'.repeat(43) } },
  }))
  await page.route('**/engine/**', (route) => route.fulfill({
    contentType: 'text/html',
    body: '<!doctype html><title>Test stream</title><video></video><input type="search" id="keyboard-input-assist" aria-hidden="true">',
  }))
  await page.goto('/')
  const streamStatus = page.getByTestId('runtime-video-status')
  const keyboard = page.getByRole('button', { name: 'Open remote keyboard' })
  await expect(streamStatus).toHaveText('Waiting for Firefox video…')
  await expect(keyboard).toBeHidden()
  await page.clock.fastForward(15_000)
  await expect(streamStatus).toHaveText('Firefox video is taking longer than expected. Try Reconnect.')
  await page.getByRole('button', { name: 'Reconnect' }).click()
  await expect(streamStatus).toHaveText('Waiting for Firefox video…')
  const frame = page.frameLocator('[data-testid="engine-frame"]')
  await frame.locator('video').evaluate((node) => {
    Object.defineProperties(node, { readyState: { value: 2 }, videoWidth: { value: 320 } })
    node.dispatchEvent(new Event('loadeddata'))
  })
  await expect(streamStatus).toBeHidden()
  await keyboard.tap()
  await expect(frame.getByRole('searchbox', { name: 'Remote Firefox text input' })).toBeFocused()
  await page.getByRole('textbox', { name: 'Website or search' }).focus()
  await expect(frame.locator('#keyboard-input-assist')).toHaveAttribute('aria-hidden', 'true')
})

test('keeps remote audio controls and volume across an engine reconnect', async ({ page }) => {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({
    json: { authenticated: true, csrfToken: 'csrf-test' },
  }))
  await page.route('**/api/v1/sessions/current', (route) => route.fulfill({ json: { session: activeSession } }))
  await page.route('**/api/v1/sessions/current/reconnect', (route) => route.fulfill({
    json: { session: { ...activeSession, streamToken: 'c'.repeat(43) } },
  }))
  await page.route('**/engine/**', (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><video></video><script>
      addEventListener('click', () => { document.body.dataset.gesture = 'received' })
      addEventListener('message', ({data}) => {
        if (data.type === 'pipelineControl') document.body.dataset.audio = String(data.enabled)
        if (data.type === 'setVolume') document.body.dataset.volume = String(data.value)
      })
    </script>`,
  }))
  await page.goto('/')
  const frame = page.frameLocator('[data-testid="engine-frame"]')
  const markVideoReady = () => frame.locator('video').evaluate((video) => {
    Object.defineProperties(video, { readyState: { value: 2 }, videoWidth: { value: 320 } })
    video.dispatchEvent(new Event('loadeddata'))
  })
  await markVideoReady()
  const player = frame.locator('body')
  await expect(player).toHaveAttribute('data-audio', 'false')
  await page.getByRole('button', { name: 'Unmute audio' }).tap()
  await expect(player).toHaveAttribute('data-gesture', 'received')
  await expect(player).toHaveAttribute('data-audio', 'true')
  await page.getByRole('slider', { name: 'Remote audio volume' }).fill('25')
  await expect(player).toHaveAttribute('data-volume', '0.25')
  await page.getByRole('button', { name: 'Reconnect' }).click()
  await expect(page.getByTestId('engine-frame')).toHaveAttribute('src', /#token=c{43}$/)
  await markVideoReady()
  await expect(player).toHaveAttribute('data-audio', 'true')
  await expect(player).toHaveAttribute('data-volume', '0.25')
  await page.getByRole('button', { name: 'Mute audio' }).tap()
  await expect(player).toHaveAttribute('data-audio', 'false')
})

test('production browser controls fit a 320px phone without horizontal overflow', async ({ page }) => {
  await page.route('**/api/v1/auth/session', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ authenticated: true, csrfToken: 'csrf-test' }),
  }))
  await page.route('**/api/v1/sessions/current', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ session: activeSession }),
  }))
  let currentUrl = 'https://example.org/'
  await page.route('**/api/v1/sessions/current/tabs', (route) => route.fulfill({
    json: {
      tabs: [{ id: 7, windowId: 1, index: 0, active: true, title: 'Example page', url: currentUrl }],
      fresh: true, history: [], bookmarks: [], historySupported: true, bookmarksSupported: true,
      historyFresh: true, bookmarksFresh: true, libraryFresh: true, librarySuppressed: false,
    },
  }))
  await page.route('**/api/v1/sessions/current/navigate', (route) => {
    currentUrl = 'https://example.net/path?token=do-not-display'
    return route.fulfill({ json: { navigated: true, address: 'https://example.org/redirect' } })
  })
  await page.route('**/engine/**', (route) => route.fulfill({
    status: 200,
    contentType: 'text/html',
    body: '<!doctype html><title>Test stream</title><video></video>',
  }))
  await page.goto('/')

  const runtime = page.getByTestId('runtime-browser')
  await expect(runtime).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  for (const label of ['Reconnect', 'End session', 'Sign out']) {
    const box = await page.getByRole('button', { name: label }).boundingBox()
    expect(box).not.toBeNull()
    expect(box!.x).toBeGreaterThanOrEqual(0)
    expect(box!.x + box!.width).toBeLessThanOrEqual(320)
  }
  for (const label of ['New tab', 'Close tab', 'Stop loading']) {
    const box = (await page.getByRole('button', { name: label, exact: true }).boundingBox())!
    expect(box.width).toBeGreaterThanOrEqual(44)
    expect(box.height).toBeGreaterThanOrEqual(44)
    expect(box.x).toBeGreaterThanOrEqual(0)
    expect(box.x + box.width).toBeLessThanOrEqual(320)
  }
  const address = page.getByRole('textbox', { name: 'Website or search' })
  await expect(address).toBeVisible()
  await expect(address).toHaveCSS('font-size', '16px')
  await expect(address).toHaveAttribute('placeholder', 'example.org')
  await address.fill('https://example.org/redirect')
  await page.getByRole('button', { name: 'Go', exact: true }).click()
  await expect(address).toHaveValue('')
  await expect(address).toHaveAttribute('placeholder', 'example.net')

  const stream = page.getByTestId('engine-frame')
  await stream.contentFrame().locator('video').evaluate((node) => {
    Object.defineProperties(node, { readyState: { value: 2 }, videoWidth: { value: 320 } })
    node.dispatchEvent(new Event('loadeddata'))
  })
  const keyboard = page.getByRole('button', { name: 'Open remote keyboard' })
  const panel = page.locator('summary', { hasText: 'Tabs & library' })
  const tabs = page.getByTestId('runtime-tabs')
  for (const [width, height] of [[320, 700], [700, 320], [1280, 800]]) {
    await page.setViewportSize({ width, height })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    const streamBefore = (await stream.boundingBox())!
    expect(streamBefore.height).toBeGreaterThan(height * (width === 320 ? 0.7 : 0.6))
    await expect(keyboard).toBeVisible()
    const keyboardBox = (await keyboard.boundingBox())!
    expect(keyboardBox.width).toBeGreaterThanOrEqual(44)
    expect(keyboardBox.height).toBeGreaterThanOrEqual(44)
    expect(keyboardBox.x + keyboardBox.width).toBeLessThanOrEqual(width)
    expect(keyboardBox.y + keyboardBox.height).toBeLessThanOrEqual(height)
    await expect(tabs).toBeHidden()
    await panel.click()
    await expect(tabs.getByText('Example page')).toBeVisible()
    expect((await stream.boundingBox())?.height).toBe(streamBefore.height)
    await page.getByRole('button', { name: 'History', exact: true }).focus()
    await page.keyboard.press('Escape')
    await expect(tabs).toBeHidden()
    await expect(panel).toBeFocused()
    await page.screenshot({ path: test.info().outputPath(`browser-${width}x${height}.png`) })
  }
  await page.setViewportSize({ width: 320, height: 700 })
  await page.addStyleTag({ content: '.runtime-header, .runtime-navigation { font-family: monospace; }' })
  await expect.poll(async () => (await stream.boundingBox())?.height ?? 0).toBeGreaterThan(490)

  await page.getByRole('button', { name: 'Expand browser view' }).tap()
  const restore = page.getByRole('button', { name: 'Restore browser controls' })
  await expect(restore).toBeVisible()
  await expect(address).toBeHidden()
  await expect(keyboard).toBeVisible()
  expect((await stream.boundingBox())?.height).toBe(700)
  await page.setViewportSize({ width: 700, height: 320 })
  await expect(restore).toBeVisible()
  expect((await stream.boundingBox())?.height).toBe(320)
  await stream.contentFrame().locator('body').press('Escape')
  await expect(address).toBeVisible()
  await expect(restore).toBeHidden()
})
