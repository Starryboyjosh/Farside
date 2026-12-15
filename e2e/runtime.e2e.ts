import { expect, test, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { setTimeout as sampleFor } from 'node:timers/promises'

const baseURL = process.env.FARSIDE_RUNTIME_URL ?? 'http://127.0.0.1:13000'
const user = process.env.FARSIDE_TEST_USER ?? 'runtime-test'
const password = process.env.FARSIDE_TEST_PASSWORD ?? ''
const browserReadyTimeout = Number(process.env.FARSIDE_RUNTIME_BROWSER_TIMEOUT_MS ?? 310_000)
const phoneTest = test.extend({ isMobile: true, hasTouch: true, viewport: { width: 390, height: 844 } })

function execFirefoxContainer(args: string[], timeout: number) {
  return execFileSync('docker', [
    'exec', '-e', 'DISPLAY=:1', '-e', 'XAUTHORITY=/config/.XDG/Xauthority',
    ...args,
  ], { encoding: 'utf8', timeout })
}

async function signIn(page: Page, username = user, secret = password) {
  await page.goto('/')
  await expect(page.getByTestId('runtime-login')).toBeVisible()
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(secret)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

async function startSession(page: Page) {
  await expect(page.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })
  if (new URL(baseURL).protocol === 'https:') {
    const cookie = (await page.context().cookies(baseURL)).find((entry) => entry.name === 'farside_session')
    expect(cookie).toMatchObject({ secure: true, httpOnly: true, sameSite: 'Strict' })
  }
  const startRequest = page.waitForRequest((request) =>
    request.url().endsWith('/api/v1/sessions') && request.method() === 'POST')
  const startedAt = performance.now()
  const startClick = page.getByRole('button', { name: 'Start Firefox' }).click()
  await startRequest
  await startClick
  await expect(page.getByRole('status')).toContainText('Starting Firefox')
  const health = await page.request.get(new URL('/healthz', baseURL).toString())
  expect(health.status(), 'worker health remains responsive while Firefox starts').toBe(200)
  // Production startup includes the bounded live uBlock probe and stream initialization.
  await expect(page.getByTestId('runtime-browser')).toBeVisible({ timeout: browserReadyTimeout })
  return startedAt
}

test.describe('Farside authenticated Firefox runtime', () => {
  test.setTimeout(370_000)

  test('denies anonymous engine access and isolates session ownership', async ({ browser }) => {
    const anonymous = await fetch(new URL('/engine/', baseURL))
    expect(anonymous.status).toBe(401)
    const first = await browser.newPage({ serviceWorkers: 'block' })
    await signIn(first)
    const ownerSockets: Array<{ closed: boolean }> = []
    first.on('websocket', (socket) => {
      const tracked = { closed: false }
      ownerSockets.push(tracked)
      socket.on('close', () => { tracked.closed = true })
    })
    await startSession(first)
    await expect(first.getByTestId('engine-frame')).toBeVisible()
    const firstSession = await (await first.request.get('/api/v1/sessions/current')).json()
    const firstStreamToken = firstSession.session.streamToken as string
    const firstFrameSource = await first.getByTestId('engine-frame').getAttribute('src')
    expect(new URL(firstFrameSource!, baseURL).hash).toBe(`#token=${encodeURIComponent(firstStreamToken)}`)

    const second = await browser.newPage({ serviceWorkers: 'block' })
    await signIn(second, process.env.FARSIDE_TEST_USER_2 ?? 'runtime-other', process.env.FARSIDE_TEST_PASSWORD_2 ?? '')
    await expect(second.getByTestId('runtime-session-start')).toBeVisible()
    const secondSession = await second.request.get('/api/v1/sessions/current')
    expect((await secondSession.json()).session).toBeNull()
    await second.getByRole('button', { name: 'Start Firefox' }).click()
    await expect(second.getByRole('alert')).toHaveText('Another browser session is active')
    expect((await second.request.get('/engine/')).status()).toBe(401)

    await expect.poll(() => ownerSockets.length, { timeout: 30_000 }).toBeGreaterThan(0)
    await first.getByRole('button', { name: 'End session' }).click()
    await expect.poll(() => ownerSockets.every((socket) => socket.closed), { timeout: 20_000 }).toBe(true)
    await expect(first.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })

    await second.getByRole('button', { name: 'Start Firefox' }).click()
    await expect(second.getByTestId('runtime-browser')).toBeVisible({ timeout: 30_000 })
    const secondSessionDetails = await (await second.request.get('/api/v1/sessions/current')).json()
    const secondStreamToken = secondSessionDetails.session.streamToken as string
    expect(secondStreamToken).not.toBe(firstStreamToken)
    const staleHandshake = await second.evaluate((token) => new Promise<string>((resolve) => {
      const encoded = btoa(token).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
      const socket = new WebSocket(`${location.origin.replace(/^http/, 'ws')}/engine/api/websockets`, ['selkies', `selkies.token.${encoded}`])
      const timeout = window.setTimeout(() => { socket.close(); resolve('timeout') }, 8_000)
      socket.addEventListener('close', (event) => { window.clearTimeout(timeout); resolve(`closed:${event.code}`) }, { once: true })
      socket.addEventListener('error', () => { window.clearTimeout(timeout); resolve('error') }, { once: true })
    }), firstStreamToken)
    expect(staleHandshake).toBe('closed:4001')
    await expect.poll(() => second.frameLocator('[data-testid="engine-frame"]').locator('video').first().evaluate((element: HTMLVideoElement) => element.readyState >= 2 && element.videoWidth > 0), { timeout: 30_000 }).toBe(true)
    await second.getByRole('button', { name: 'End session' }).click()
    await expect(second.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })
    await first.getByRole('button', { name: 'Sign out' }).click()
    await second.getByRole('button', { name: 'Sign out' }).click()
    await first.close(); await second.close()
  })

  test('streams real Firefox, carries input, and reconnects after offline', async ({ page, context }) => {
    const streamEndpoint = new URL('/engine/api/websockets', baseURL)
    streamEndpoint.protocol = streamEndpoint.protocol === 'https:' ? 'wss:' : 'ws:'
    const sockets: Array<{ closed: boolean }> = []
    const inputFrames: string[] = []
    const frameTags: number[] = []
    let receivedBytes = 0
    let firstVideoPayloadAt: number | undefined
    page.on('websocket', (socket) => {
      const url = new URL(socket.url())
      if (url.origin !== streamEndpoint.origin || url.pathname !== streamEndpoint.pathname) return
      const tracked = { closed: false }
      sockets.push(tracked)
      socket.on('close', () => { tracked.closed = true })
      socket.on('framesent', (frame) => {
        if (typeof frame.payload !== 'string') return
        inputFrames.push(frame.payload)
      })
      socket.on('framereceived', (frame) => {
        receivedBytes += Buffer.byteLength(frame.payload)
        if (typeof frame.payload !== 'string' && frame.payload.byteLength) {
          const tag = frame.payload[0]
          frameTags.push(tag)
          if (tag === 4) firstVideoPayloadAt ??= performance.now()
        }
      })
    })

    await signIn(page)
    const startedAt = await startSession(page)
    const sessionVisibleMs = Math.round(performance.now() - startedAt)

    const video = page.frameLocator('[data-testid="engine-frame"]').locator('video').first()
    const hasOpenStream = () => sockets.some(({ closed }) => !closed)
    await expect.poll(hasOpenStream, { timeout: 30_000 }).toBe(true)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.readyState >= 2 && element.videoWidth > 0), { timeout: 30_000 }).toBe(true)
    const firstVideoObservedMs = Math.round(performance.now() - startedAt)
    await expect(page.getByTestId('runtime-video-status')).toBeHidden()
    const firstVideoTime = await video.evaluate((element: HTMLVideoElement) => element.currentTime)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.currentTime), { timeout: 10_000 }).toBeGreaterThan(firstVideoTime + 0.5)
    expect(frameTags).toContain(4)
    await video.screenshot({ path: 'test-results/runtime-browser-live.png' })

    const sampleStream = async () => {
      const videoState = await video.evaluate((element: HTMLVideoElement) => {
        const { totalVideoFrames, droppedVideoFrames } = element.getVideoPlaybackQuality()
        return { width: element.videoWidth, height: element.videoHeight, totalVideoFrames, droppedVideoFrames }
      })
      return { ...videoState, bytes: receivedBytes, at: performance.now() }
    }
    const idleStart = await sampleStream()
    await sampleFor(3_000)
    const idleEnd = await sampleStream()

    const searchQuery = `farside-live-search-${Date.now()}`
    const searchResponsePromise = page.waitForResponse((response) =>
      response.url().endsWith('/api/v1/sessions/current/navigate') && response.request().method() === 'POST')
    await page.getByRole('textbox', { name: 'Website or search' }).fill(searchQuery)
    await page.getByRole('button', { name: 'Go' }).click()
    const searchResponse = await searchResponsePromise
    expect(searchResponse.ok()).toBe(true)
    const searchResult = await searchResponse.json() as { address: string }
    const searchTarget = new URL(searchResult.address)
    expect(searchTarget.protocol).toBe('https:')
    expect([...searchTarget.searchParams.values()]).toContain(searchQuery)
    const searchVideoTime = await video.evaluate((element: HTMLVideoElement) => element.currentTime)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.currentTime), { timeout: 10_000 }).toBeGreaterThan(searchVideoTime + 0.5)
    await video.screenshot({ path: 'test-results/runtime-browser-search-live.png' })

    const bounds = await video.boundingBox()
    expect(bounds).not.toBeNull()
    await page.mouse.click(bounds!.x + 490, bounds!.y + 78)
    await page.keyboard.press('Control+L')
    await page.keyboard.type(`Farside remote browser ${Date.now()}`)
    await page.keyboard.press('Enter')
    await expect.poll(() => inputFrames.filter((frame) => /^(kd|ku),/.test(frame)).length, { timeout: 5_000 }).toBeGreaterThan(0)
    await page.mouse.wheel(0, 420)
    await expect.poll(() => inputFrames.some((frame) => {
      const [kind, x, y, buttonMask, notches] = frame.split(',')
      return kind === 'm2' && x === '0' && y === '0' && (Number(buttonMask) & 24) !== 0 && Number(notches) > 0
    }), { timeout: 5_000 }).toBe(true)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.currentTime), { timeout: 10_000 }).toBeGreaterThan(firstVideoTime + 1)
    const interactionEnd = await sampleStream()

    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByTestId('engine-frame')).toBeVisible()
    await expect.poll(async () => (await page.getByTestId('engine-frame').boundingBox())?.width).toBe(390)
    await page.getByRole('button', { name: 'Expand browser view' }).click()
    await expect(page.getByRole('textbox', { name: 'Website or search' })).toBeHidden()
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) =>
      element.videoWidth === 390 && element.videoHeight >= 800), { timeout: 15_000 }).toBe(true)
    await page.screenshot({ path: 'test-results/runtime-browser-expanded-live.png' })
    const beforeOffline = await (await page.request.get('/api/v1/sessions/current')).json()
    await context.setOffline(true)
    await expect(page.getByTestId('runtime-offline')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Reconnect' })).toBeVisible()
    await expect.poll(hasOpenStream).toBe(false)

    const networkRestoredAt = performance.now()
    await context.setOffline(false)
    await expect.poll(hasOpenStream, { timeout: 30_000 }).toBe(true)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.readyState >= 2 && element.videoWidth > 0), { timeout: 30_000 }).toBe(true)
    const autoRecoveryVideoObservedMs = Math.round(performance.now() - networkRestoredAt)
    await expect(page.getByTestId('runtime-video-status')).toBeHidden()
    const afterRecovery = await (await page.request.get('/api/v1/sessions/current')).json()
    expect(afterRecovery.session.id).toBe(beforeOffline.session.id)

    const previousFrame = await page.getByTestId('engine-frame').elementHandle()
    const reconnectResponse = page.waitForResponse((response) =>
      response.url().endsWith('/api/v1/sessions/current/reconnect') && response.request().method() === 'POST')
    const reconnectedAt = performance.now()
    await page.getByRole('button', { name: 'Reconnect' }).click()
    expect((await reconnectResponse).ok()).toBe(true)
    await previousFrame.waitForElementState('hidden')
    await expect.poll(hasOpenStream, { timeout: 30_000 }).toBe(true)
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) => element.readyState >= 2 && element.videoWidth > 0), { timeout: 30_000 }).toBe(true)
    const reconnectVideoObservedMs = Math.round(performance.now() - reconnectedAt)
    await expect(page.getByTestId('runtime-video-status')).toBeHidden()
    const reconnectVideo = await sampleStream()
    const summarizeSample = (start: typeof idleStart, end: typeof idleStart) => ({
      elapsedMs: Math.round(end.at - start.at),
      websocketPayloadKbps: Math.round((end.bytes - start.bytes) * 8 / (end.at - start.at)),
      videoFrames: end.totalVideoFrames - start.totalVideoFrames,
      droppedVideoFrames: end.droppedVideoFrames - start.droppedVideoFrames,
    })
    console.log(`Selkies stream baseline: ${JSON.stringify({
      sessionVisibleMs,
      firstVideoPayloadMs: firstVideoPayloadAt === undefined ? null : Math.round(firstVideoPayloadAt - startedAt),
      firstVideoObservedMs,
      autoRecoveryVideoObservedMs,
      reconnectVideoObservedMs,
      desktopVideo: { width: idleStart.width, height: idleStart.height },
      reconnectVideo: { width: reconnectVideo.width, height: reconnectVideo.height },
      idle: summarizeSample(idleStart, idleEnd),
      searchAndInput: summarizeSample(idleEnd, interactionEnd),
    })}`)

    if (process.env.FARSIDE_TEST_SIGNED_TABS === '1') {
      await test.step('read a real redirect and tab selection through signed native messaging', async () => {
        const tabs = async () => {
          const response = await page.request.get('/api/v1/sessions/current/tabs')
          if (!response.ok()) return []
          const snapshot = await response.json() as { fresh: boolean; tabs: Array<{ id: number; index: number; active: boolean; url: string }> }
          return snapshot.fresh ? snapshot.tabs : []
        }
        const active = async () => (await tabs()).find((tab) => tab.active)
        await page.getByLabel('Website or search').fill('https://httpbin.org/redirect-to?url=https%3A%2F%2Fexample.org%2F')
        await page.getByRole('button', { name: 'Go', exact: true }).click()
        await expect.poll(async () => (await active())?.url, { timeout: 30_000 }).toBe('https://example.org/')
        await expect(page.getByLabel('Website or search')).toHaveAttribute('placeholder', 'example.org')
        const originalTab = (await active())!.id
        const originalTabs = await tabs()
        const originalCount = originalTabs.length
        const firstTab = originalTabs.find((tab) => tab.index === 0)!
        await page.getByRole('button', { name: 'New tab', exact: true }).click()
        await expect.poll(async () => (await tabs()).length).toBe(originalCount + 1)
        await expect.poll(async () => {
          const tab = await active()
          return Boolean(tab && tab.id !== originalTab)
        }).toBe(true)
        const addedTab = (await active())!.id
        expect(addedTab).not.toBe(originalTab)
        const videoBounds = (await video.boundingBox())!
        const tabRow = videoBounds.y + 48
        await page.mouse.click(videoBounds.x + videoBounds.width * 0.2, tabRow)
        await expect.poll(async () => (await active())?.id).toBe(firstTab.id)
        await page.mouse.click(videoBounds.x + videoBounds.width * (originalCount === 1 ? 0.7 : 0.84), tabRow)
        await expect.poll(async () => (await active())?.id).toBe(addedTab)
        await page.getByRole('button', { name: 'Close tab', exact: true }).click()
        await expect.poll(async () => {
          const snapshot = await tabs()
          return snapshot.length === originalCount && snapshot.some((tab) => tab.id === originalTab)
            && !snapshot.some((tab) => tab.id === addedTab)
        }).toBe(true)
      })
    }
    await page.getByRole('button', { name: 'End session' }).click()
    await expect(page.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: 'Sign out' }).click()
  })

  phoneTest('scrolls with touch, enters text, navigates, and preserves a tap-authorized Firefox popup', async ({ page, context }) => {
    const project = process.env.FARSIDE_TEST_PROJECT_NAME
    test.skip(!project || !/^farside-stream-smoke-[a-f0-9]{10}$/.test(project),
      'requires the uniquely named disposable runtime smoke project')

    await signIn(page)
    await startSession(page)
    const containers = execFileSync('docker', [
      'ps', '--no-trunc', '-q', '--filter', `label=com.docker.compose.project=${project}`,
      '--filter', 'label=com.docker.compose.service=browser',
    ], { encoding: 'utf8' }).trim().split(/\s+/).filter(Boolean)
    expect(containers).toHaveLength(1)
    expect(containers[0]).toMatch(/^[a-f0-9]{64}$/)

    const fixture = String.raw`
import os, pathlib
root = pathlib.Path('/proc')
profile = None
for item in root.iterdir():
    if not item.name.isdigit(): continue
    try:
        comm = (item / 'comm').read_text(encoding='ascii').strip()
        args = (item / 'cmdline').read_bytes().split(b'\0')
        if comm == 'firefox' and b'--profile' in args:
            profile = pathlib.Path(os.fsdecode(args[args.index(b'--profile') + 1]))
            break
    except OSError:
        continue
if profile is None or not profile.is_dir(): raise SystemExit('active Firefox profile not found')
path = profile / 'farside-popup-policy-test.html'
destination = profile / 'farside-navigation-test.html'
destination.write_text('''<!doctype html>
<meta charset="utf-8"><title>Farside navigation probe: destination</title>
<script>
if (performance.getEntriesByType('navigation')[0]?.type === 'reload') {
  document.title = 'Farside navigation probe: reloaded';
}
</script>''', encoding='utf-8')
path.write_text('''<!doctype html>
<meta charset="utf-8"><title>Farside popup policy probe: loading</title>
<style>
html,body{margin:0}body{min-height:240vh}
button{position:fixed;inset:41% auto auto 0;width:38%;height:32%;font:20px sans-serif}
input{position:fixed;inset:10% 0 auto;width:100%;height:29%;box-sizing:border-box;font:32px sans-serif}
a{position:fixed;inset:auto 0 0;height:21%;display:grid;place-items:center;background:white;font:24px sans-serif}
</style>
<button id="open">Open popup</button>
<input aria-label="Text entry probe" hidden>
<a href="farside-navigation-test.html">Open navigation fixture</a>
<script>
const textField = document.querySelector('input');
setTimeout(() => {
  const result = window.open('https://example.com/?farside-popup=delayed', '_blank', 'popup=yes,width=640,height=480');
  document.title = result ? 'Farside popup policy probe: delayed opened' : 'Farside popup policy probe: delayed blocked';
}, 1000);
window.addEventListener('scroll', () => {
  if (window.scrollY > 0 && textField.hidden) {
    textField.hidden = false;
    document.title += ' · scrolled';
  }
});
textField.addEventListener('focus', () => {
  document.title = 'Farside text entry probe: focused · scrolled';
});
textField.addEventListener('input', (event) => {
  document.title = 'Farside text entry probe: [' + event.target.value + ']';
});
document.querySelector('#open').addEventListener('click', () => {
  const result = window.open('about:blank', '_blank', 'popup=yes,width=640,height=480');
  document.title = result ? 'Farside popup policy probe: user click allowed' : 'Farside popup policy probe: user click blocked';
  if (result) setTimeout(() => {
    result.location.href = 'https://example.com/?farside-popup=async-user-click';
  }, 600);
});
</script>''', encoding='utf-8')
for fixture in (path, destination):
    os.chown(fixture, 911, 911)
    os.chmod(fixture, 0o400)
print(path.as_uri())
`
    const fixtureUri = execFileSync('docker', ['exec', containers[0], 'python3', '-c', fixture],
      { encoding: 'utf8', timeout: 10_000 }).trim()
    expect(fixtureUri).toMatch(/^file:\/\/\/farside-data\/profiles\/users\/.+\/farside-popup-policy-test\.html$/)

    const openFixture = String.raw`
import os, subprocess, time
env = os.environ.copy()
env['DISPLAY'] = env.get('DISPLAY', ':1')
windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--class', 'firefox'],
                         check=True, capture_output=True, text=True, env=env).stdout.split()
if not windows: raise SystemExit('no visible Firefox window found')
window = windows[-1]
for args in (['windowfocus', '--sync', window], ['key', 'ctrl+l'],
             ['type', '--clearmodifiers', '--delay', '0', os.environ['FARSIDE_POPUP_FIXTURE_URI']],
             ['key', 'Return']):
    subprocess.run(['xdotool', *args], check=True, env=env, timeout=5)
time.sleep(2)
`
    execFirefoxContainer(['-e', `FARSIDE_POPUP_FIXTURE_URI=${fixtureUri}`,
      containers[0], 'python3', '-c', openFixture], 15_000)

    const readWindowState = String.raw`
import json, os, subprocess
env = os.environ.copy()
env['DISPLAY'] = env.get('DISPLAY', ':1')
ids = subprocess.run(['xdotool', 'search', '--onlyvisible', '--class', 'firefox'],
                     check=True, capture_output=True, text=True, env=env).stdout.split()
titles = []
for window in ids:
    result = subprocess.run(['xdotool', 'getwindowname', window],
                            check=False, capture_output=True, text=True, env=env)
    titles.append(result.stdout.strip() if result.returncode == 0 else '')
print(json.dumps({
    'window_count': len(ids),
    'delayed_blocked': any('Farside popup policy probe: delayed blocked' in title for title in titles),
    'delayed_opened': any('Farside popup policy probe: delayed opened' in title for title in titles),
    'user_click_allowed': any('Farside popup policy probe: user click allowed' in title for title in titles),
    'user_click_blocked': any('Farside popup policy probe: user click blocked' in title for title in titles),
    'example_visible': any('Example Domain' in title for title in titles),
    'scrolled': any(' · scrolled' in title for title in titles),
    'text_focused': any('Farside text entry probe: focused' in title for title in titles),
    'text_entered': any('Farside text entry probe: [Farside, cafes]' in title for title in titles),
    'text_corrected': any('Farside text entry probe: [Farside, caf]' in title for title in titles),
    'text_composed': any('Farside text entry probe: [Farside, café]' in title for title in titles),
    'origin_visible': any(title.startswith(('Farside popup policy probe:', 'Farside text entry probe:')) for title in titles),
    'destination_visible': any('Farside navigation probe: destination' in title for title in titles),
    'destination_reloaded': any('Farside navigation probe: reloaded' in title for title in titles),
    'untitled_document_visible': any(title in ('Mozilla Firefox', 'New Tab — Mozilla Firefox') for title in titles),
}, sort_keys=True))
`
    const windowState = async () => JSON.parse(execFirefoxContainer([
      containers[0], 'python3', '-c', readWindowState,
    ], 10_000)) as {
      window_count: number
      delayed_blocked: boolean
      delayed_opened: boolean
      user_click_allowed: boolean
      user_click_blocked: boolean
      example_visible: boolean
      scrolled: boolean
      text_focused: boolean
      text_entered: boolean
      text_corrected: boolean
      text_composed: boolean
      origin_visible: boolean
      destination_visible: boolean
      destination_reloaded: boolean
      untitled_document_visible: boolean
    }

    await expect.poll(async () => (await windowState()).delayed_blocked, { timeout: 15_000 }).toBe(true)
    const beforeUserGesture = await windowState()
    expect(beforeUserGesture.delayed_opened).toBe(false)
    expect(beforeUserGesture.user_click_allowed).toBe(false)
    expect(beforeUserGesture.user_click_blocked).toBe(false)
    expect(beforeUserGesture.example_visible).toBe(false)

    const engine = page.frameLocator('[data-testid="engine-frame"]')
    const video = engine.locator('video').first()
    await expect.poll(() => video.evaluate((element: HTMLVideoElement) =>
      element.readyState >= 2 && element.videoWidth === 390 && element.videoHeight >= 600), { timeout: 30_000 }).toBe(true)
    const bounds = await video.boundingBox()
    expect(bounds).not.toBeNull()
    const x = bounds!.x + bounds!.width / 2
    const y = bounds!.y + bounds!.height * 0.7
    await page.touchscreen.tap(x, y)
    // The bundled Selkies client scrolls when two fingers move together.
    const touchPoints = (vertical: number) => [
      { x: x - 20, y: vertical, id: 1 }, { x: x + 20, y: vertical, id: 2 },
    ]
    const cdp = await context.newCDPSession(page)
    try {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: touchPoints(y) })
      for (let step = 1; step <= 8; step++) {
        // Deliver the positions across frames, as a moving finger would.
        await sampleFor(24)
        await cdp.send('Input.dispatchTouchEvent', {
          type: 'touchMove',
          touchPoints: touchPoints(y - bounds!.height * 0.3 * step / 8),
        })
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    } finally {
      await cdp.detach()
    }
    await expect.poll(async () => (await windowState()).scrolled, { timeout: 10_000 }).toBe(true)
    expect((await windowState()).user_click_allowed).toBe(false)

    await page.touchscreen.tap(x, bounds!.y + bounds!.height * 0.4)
    await expect.poll(async () => (await windowState()).text_focused).toBe(true)
    await page.getByRole('button', { name: 'Open remote keyboard' }).tap({ timeout: 10_000 })
    await expect(engine.getByRole('searchbox', { name: 'Remote Firefox text input' })).toBeFocused()
    await page.keyboard.insertText('Farside, cafes')
    await expect.poll(async () => (await windowState()).text_entered).toBe(true)
    await page.keyboard.press('Backspace')
    await page.keyboard.press('Backspace')
    await expect.poll(async () => (await windowState()).text_corrected).toBe(true)
    const ime = await context.newCDPSession(page)
    try {
      await ime.send('Input.imeSetComposition', { text: 'é', selectionStart: 1, selectionEnd: 1 })
      await ime.send('Input.insertText', { text: 'é' })
    } finally {
      await ime.detach()
    }
    await expect.poll(async () => (await windowState()).text_composed).toBe(true)

    await page.touchscreen.tap(bounds!.x + bounds!.width * 0.2, bounds!.y + bounds!.height * 0.64)

    await expect.poll(async () => {
      const state = await windowState()
      return state.user_click_allowed && state.example_visible
    }, { timeout: 20_000 }).toBe(true)
    const afterUserGesture = await windowState()
    expect(afterUserGesture.user_click_blocked).toBe(false)
    // Dismiss the popup with its streamed title-bar close button.
    await page.touchscreen.tap(bounds!.x + bounds!.width - 19, bounds!.y + 15)
    await expect.poll(async () => (await windowState()).window_count).toBe(1)
    execFirefoxContainer([
      containers[0], 'xdotool', 'search', '--onlyvisible', '--name',
      'Farside popup policy probe: user click allowed', 'windowactivate', '--sync', '%1',
    ], 10_000)
    await test.step('verify the shell controls change the streamed Firefox tab', async () => {
      await page.touchscreen.tap(x, bounds!.y + bounds!.height * 0.9)
      await expect.poll(async () => (await windowState()).destination_visible).toBe(true)
      await page.getByRole('button', { name: 'Back', exact: true }).tap()
      await expect.poll(async () => (await windowState()).origin_visible).toBe(true)
      await page.getByRole('button', { name: 'Forward', exact: true }).tap()
      await expect.poll(async () => (await windowState()).destination_visible).toBe(true)
      await page.getByRole('button', { name: 'Reload', exact: true }).tap()
      await expect.poll(async () => (await windowState()).destination_reloaded).toBe(true)
      await page.getByRole('button', { name: 'New tab', exact: true }).tap()
      await expect.poll(async () => (await windowState()).untitled_document_visible).toBe(true)
      // The Firefox tab strip sits below its native title bar at this viewport.
      const tabRow = bounds!.y + 48
      const newTabX = bounds!.x + bounds!.width * 0.7
      await page.touchscreen.tap(bounds!.x + bounds!.width * 0.2, tabRow)
      await expect.poll(async () => (await windowState()).destination_reloaded).toBe(true)
      await page.touchscreen.tap(newTabX, tabRow)
      await expect.poll(async () => (await windowState()).untitled_document_visible).toBe(true)
      await page.getByRole('button', { name: 'Close tab', exact: true }).tap()
      await expect.poll(async () => (await windowState()).destination_reloaded).toBe(true)
      await page.getByRole('button', { name: 'Back', exact: true }).tap()
      await expect.poll(async () => (await windowState()).origin_visible).toBe(true)
      await page.getByRole('button', { name: 'Close tab', exact: true }).tap()
      await expect.poll(async () => {
        const state = await windowState()
        return state.window_count === 1 && state.untitled_document_visible && !state.origin_visible
      }).toBe(true)
      await expect(page.getByTestId('runtime-video-status')).toBeHidden()
    })

    await test.step('stop a pending public navigation in Firefox', async () => {
      const navigateTo = async (address: string) => {
        await page.getByRole('textbox', { name: 'Website or search' }).fill(address)
        const reply = page.waitForResponse((response) =>
          response.url().endsWith('/api/v1/sessions/current/navigate') && response.request().method() === 'POST')
        await page.getByRole('button', { name: 'Go', exact: true }).tap()
        expect((await reply).ok()).toBe(true)
      }
      await navigateTo('https://example.com/')
      await expect.poll(async () => (await windowState()).example_visible).toBe(true)
      const remoteAddresses = new Set(execFirefoxContainer([containers[0], 'getent', 'ahostsv4', 'httpbingo.org'], 10_000)
        .trim().split('\n').filter(Boolean).map((row) => `${row.split(/\s+/)[0]}:443`))
      expect(remoteAddresses.size).toBeGreaterThan(0)
      const hasPendingConnection = () => {
        const sockets = execFirefoxContainer([containers[0], 'ss', '-4Htn', 'state', 'established'], 10_000)
        return sockets.split('\n').some((row) => remoteAddresses.has(row.trim().split(/\s+/).at(-1) ?? ''))
      }
      expect(hasPendingConnection()).toBe(false)
      const delayUrl = `https://httpbingo.org/delay/8?farside-stop-${Date.now()}`
      await navigateTo(delayUrl + '-cancel')
      await expect.poll(hasPendingConnection, { intervals: [100, 200, 500] }).toBe(true)
      await page.getByRole('button', { name: 'Stop loading' }).tap()
      // A completed response would replace Example Domain after the server delay.
      await sampleFor(9_000)
      expect(await windowState()).toMatchObject({ window_count: 1, example_visible: true })
      const controlStartedAt = performance.now()
      await navigateTo(delayUrl + '-complete')
      // Firefox's JSON viewer intentionally uses a generic window title.
      await expect.poll(windowState, { timeout: 20_000 }).toMatchObject({
        window_count: 1, example_visible: false, untitled_document_visible: true,
      })
      expect(performance.now() - controlStartedAt).toBeGreaterThanOrEqual(7_000)
    })

    console.log(`Firefox popup policy interaction evidence: ${JSON.stringify({
      delayedPopupBlocked: beforeUserGesture.delayed_blocked,
      userClickPopupAllowed: afterUserGesture.user_click_allowed,
      userClickPopupBlocked: afterUserGesture.user_click_blocked,
      publicPopupVisible: afterUserGesture.example_visible,
      touchScrollObserved: true,
      mobileTextEntryObserved: true,
      shellNavigationObserved: true,
      stopLoadingObserved: true,
      visibleFirefoxWindows: afterUserGesture.window_count,
    })}`)

    await page.getByRole('button', { name: 'End session' }).click()
    await expect(page.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: 'Sign out' }).click()
  })

  test('captures read-only Firefox sandbox and process confinement evidence', async ({ page }) => {
    const project = process.env.FARSIDE_TEST_PROJECT_NAME
    test.skip(!project || !/^farside-stream-smoke-[a-f0-9]{10}$/.test(project),
      'requires the uniquely named disposable runtime smoke project')

    await signIn(page)
    await startSession(page)
    const video = page.frameLocator('[data-testid="engine-frame"]').locator('video').first()

    const containers = execFileSync('docker', [
      'ps', '--no-trunc', '-q', '--filter', `label=com.docker.compose.project=${project}`,
      '--filter', 'label=com.docker.compose.service=browser',
    ], { encoding: 'utf8' }).trim().split(/\s+/).filter(Boolean)
    expect(containers).toHaveLength(1)
    expect(containers[0]).toMatch(/^[a-f0-9]{64}$/)

    const videoReady = await video.evaluate((element: HTMLVideoElement) =>
      element.readyState >= 2 && element.videoWidth > 0).catch(() => false)
    if (videoReady) {
    const openSupport = String.raw`
import os, subprocess, time
env = os.environ.copy()
env['DISPLAY'] = env.get('DISPLAY', ':1')
windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--class', 'firefox'],
                         check=True, capture_output=True, text=True, env=env).stdout.split()
if not windows: raise SystemExit('no visible Firefox window found')
window = windows[-1]
for args in (['windowfocus', '--sync', window], ['key', 'ctrl+l'],
             ['type', '--clearmodifiers', '--delay', '0', 'https://example.com/'],
             ['key', 'Return']):
    subprocess.run(['xdotool', *args], check=True, env=env, timeout=5)
time.sleep(5)
for args in (['key', 'ctrl+t'], ['type', '--clearmodifiers', '--delay', '0', 'about:support'],
             ['key', 'Return']):
    subprocess.run(['xdotool', *args], check=True, env=env, timeout=5)
time.sleep(5)
for args in (['key', 'ctrl+f'], ['type', '--clearmodifiers', '--delay', '0', 'Sandbox'],
             ['key', 'Escape']):
    subprocess.run(['xdotool', *args], check=True, env=env, timeout=5)
`
    execFirefoxContainer([containers[0], 'python3', '-c', openSupport], 20_000)
    await page.waitForTimeout(1_000)
    const screenshotPath = 'test-results/firefox-sandbox-about-support.png'
    await video.screenshot({ path: screenshotPath })
    const detailScreenshotPath = 'test-results/firefox-sandbox-about-support-detail.png'
    const scrollSandbox = String.raw`
import os, subprocess
env = os.environ.copy()
env['DISPLAY'] = env.get('DISPLAY', ':1')
windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--class', 'firefox'],
                         check=True, capture_output=True, text=True, env=env).stdout.split()
subprocess.run(['xdotool', 'windowfocus', '--sync', windows[-1]], check=True, env=env, timeout=5)
subprocess.run(['xdotool', 'mousemove', '800', '400', 'click', '--repeat', '4', '5'],
               check=True, env=env, timeout=5)
`
    execFirefoxContainer([containers[0], 'python3', '-c', scrollSandbox], 10_000)
    await page.waitForTimeout(1_000)
    await video.screenshot({ path: detailScreenshotPath })
    console.log(`Firefox about:support Sandbox captures: ${screenshotPath}, ${detailScreenshotPath}`)
    } else {
      console.warn('Selkies video was not ready; proceeding with independent read-only /proc confinement capture')
    }

    const probe = String.raw`
import json, os, pathlib
proc = pathlib.Path('/proc')
allowed = {b'MOZ_DISABLE_CONTENT_SANDBOX', b'MOZ_DISABLE_GMP_SANDBOX',
           b'MOZ_DISABLE_RDD_SANDBOX', b'MOZ_DISABLE_SOCKET_PROCESS_SANDBOX',
           b'MOZ_DISABLE_UTILITY_SANDBOX'}
def process(pid, role):
    root = proc / str(pid)
    lines = (root / 'status').read_text(encoding='ascii').splitlines()
    values = {}
    for line in lines:
        key, _, value = line.partition(':')
        if key in {'Uid', 'NSpid', 'NoNewPrivs', 'Seccomp', 'Seccomp_filters'}:
            values[key] = value.strip()
    try:
        environ = (root / 'environ').read_bytes().split(b'\0')
        env_readable = True
    except (OSError, PermissionError):
        environ = []
        env_readable = False
    flags = (sorted(item.split(b'=', 1)[0].decode('ascii', 'replace')
                    for item in environ if item.split(b'=', 1)[0] in allowed and
                    len(item.split(b'=', 1)) == 2 and item.split(b'=', 1)[1] not in {b'', b'0'})
             if env_readable else None)
    namespaces = {}
    for name in ('user', 'pid', 'net', 'mnt'):
        try: namespaces[name] = os.stat(root / 'ns' / name).st_ino
        except OSError: namespaces[name] = None
    return {'pid': pid, 'role': role, **values, 'namespaces': namespaces,
            'environment_readable': env_readable,
            'sandbox_disable_env_names_set': flags}
baseline = process(1, 'container-init')
firefox = []
observed = []
for item in proc.iterdir():
    if not item.name.isdigit(): continue
    try:
        command = (item / 'cmdline').read_bytes().split(b'\0')
        comm = (item / 'comm').read_text(encoding='ascii', errors='replace').strip()
        joined = b' '.join(command).lower()
        # Firefox's Linux process name is "Web Content" for content children;
        # the command line retains the parent's Firefox arguments but may not
        # expose the internal "-contentproc" token in this image.
        is_content = comm.lower().startswith(('web content', 'isolated web co'))
        is_parent = comm.lower() == 'firefox'
        is_firefox = is_parent or is_content
        if not is_firefox: continue
        observed.append({'pid': int(item.name), 'comm': comm,
                         'firefox_command_marker': b'firefox' in joined,
                         'contentproc_command_marker': is_content})
        role = 'content' if is_content else 'parent'
        firefox.append(process(int(item.name), role))
    except (OSError, PermissionError, ProcessLookupError):
        continue
parents = [item for item in firefox if item['role'] == 'parent']
contents = [item for item in firefox if item['role'] == 'content']
if not parents or not contents:
    print(json.dumps({'error': 'Firefox parent/content process could not both be identified',
                      'observed_process_markers': observed}, sort_keys=True), flush=True)
    raise SystemExit(2)
print(json.dumps({'container_baseline': baseline, 'firefox_parent': parents[0],
                  'firefox_content_processes': contents}, sort_keys=True))
`
    let report: string
    try {
      report = execFileSync('docker', ['exec', containers[0], 'python3', '-c', probe],
        { encoding: 'utf8', timeout: 10_000 })
    } catch (caught) {
      const output = caught as { stdout?: Buffer; stderr?: Buffer }
      console.log(`Firefox process identification diagnostic: ${output.stdout?.toString() ?? ''}`)
      throw caught
    }
    const state = JSON.parse(report) as {
      container_baseline: { Seccomp?: string; Seccomp_filters?: string }
      firefox_parent: { Seccomp?: string; Seccomp_filters?: string; namespaces: Record<string, number | null> }
      firefox_content_processes: Array<{ Seccomp?: string; Seccomp_filters?: string; namespaces: Record<string, number | null> }>
    }
    expect(state.firefox_parent.Seccomp).toBeDefined()
    expect(state.firefox_content_processes.length).toBeGreaterThan(0)
    expect(state.firefox_content_processes[0].Seccomp).toBeDefined()
    console.log(`Firefox /proc sandbox state: ${JSON.stringify(state)}`)
  })
})
