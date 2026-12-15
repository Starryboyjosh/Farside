import { createHash, randomBytes } from 'node:crypto'
import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, realpathSync, rmSync, statfsSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { createProfileStoreGuard } from './profile_store_guard'

const profileStore = process.env.FARSIDE_TEST_PROFILE_STORE_DIR
const browserContainer = process.env.FARSIDE_TEST_BROWSER_CONTAINER
const composeProject = process.env.FARSIDE_TEST_COMPOSE_PROJECT
const browserImage = process.env.FARSIDE_TEST_BROWSER_IMAGE
const firstUser = process.env.FARSIDE_TEST_USER ?? 'runtime-test'
const firstPassword = process.env.FARSIDE_TEST_PASSWORD ?? ''
const secondUser = process.env.FARSIDE_TEST_USER_2 ?? 'runtime-other'
const secondPassword = process.env.FARSIDE_TEST_PASSWORD_2 ?? ''
async function waitWithProfileStoreHeadroom(page: Page, assertHeadroom: () => void, durationMs: number) {
  const deadline = Date.now() + durationMs
  while (Date.now() < deadline) {
    assertHeadroom()
    await page.waitForTimeout(Math.min(1_000, deadline - Date.now()))
  }
  assertHeadroom()
}

let activeProfileStoreMonitor: ReturnType<typeof createProfileStoreGuard> | undefined
let activeDisposableBrowserId: string | undefined

test.afterEach(async ({ browser }, testInfo) => {
  const storeMonitor = activeProfileStoreMonitor
  const browserId = activeDisposableBrowserId
  activeProfileStoreMonitor = undefined
  activeDisposableBrowserId = undefined
  let cleanupError: unknown
  try {
    try {
      storeMonitor?.close()
    } catch (error) {
      cleanupError = error
    }
    if ((testInfo.status !== testInfo.expectedStatus || cleanupError) && browserId) {
      try {
        execFileSync('docker', ['stop', browserId], { encoding: 'utf8', timeout: 15_000 })
      } catch (error) {
        cleanupError ??= error
      }
    }
  } finally {
    await Promise.all(browser.contexts().map((context) => context.close()))
  }
  if (cleanupError) throw cleanupError
})

function required(name: string, value: string | undefined): string {
  if (!value) throw new Error(`${name} is required for the disposable profile acceptance test`)
  return value
}

function inspectProfile(browserId: string, username: string, cookieName: string, expectedValue: string): {
  exists: boolean
  cookie: boolean
  visited: boolean
  profileId: string
  files: string[]
  fileBytes: Record<string, number>
  cookieRowsWithName: number
  cookieRows: Array<{ host: string; path: string; expiry: number; secure: boolean; httpOnly: boolean; sameSite: number }>
  databaseCheck: string
} {
  const store = resolve(required('FARSIDE_TEST_PROFILE_STORE_DIR', profileStore))
  const image = required('FARSIDE_TEST_BROWSER_IMAGE', browserImage)
  if (!existsSync(store)) throw new Error(`profile store does not exist: ${store}`)
  const userId = createHash('sha256').update(username.toLowerCase(), 'utf8').digest('hex')
  const profile = `/farside-data/profiles/users/${userId}`
  const readSnapshot = [
    'import base64, json, pathlib, sys',
    'profile = pathlib.Path(sys.argv[1])',
    'files = {}',
    'sizes = {}',
    'for name in ("cookies.sqlite", "cookies.sqlite-wal", "places.sqlite", "places.sqlite-wal"):',
    '    path = profile / name',
    '    if path.is_file():',
    '        files[name] = base64.b64encode(path.read_bytes()).decode("ascii")',
    '        sizes[name] = path.stat().st_size',
    'print(json.dumps({"exists": profile.is_dir(), "files": files, "sizes": sizes}))',
  ].join('\n')
  const snapshotDir = mkdtempSync('/tmp/farside-profile-inspect-')
  try {
    const snapshot = JSON.parse(execFileSync('docker', [
      'exec', browserId, 'python3', '-c', readSnapshot, profile,
    ], { encoding: 'utf8', timeout: 15_000, maxBuffer: 64 * 1024 * 1024 })) as {
      exists: boolean
      files: Record<string, string>
      sizes: Record<string, number>
    }
    const diagnostic = {
      profileId: userId,
      files: Object.keys(snapshot.files).sort(),
      fileBytes: snapshot.sizes,
    }
    if (!snapshot.exists || !snapshot.files['cookies.sqlite'] || !snapshot.files['places.sqlite']) {
      return { exists: snapshot.exists, cookie: false, visited: false, ...diagnostic, cookieRowsWithName: 0, cookieRows: [], databaseCheck: 'not-run' }
    }
    for (const [name, data] of Object.entries(snapshot.files)) {
      writeFileSync(`${snapshotDir}/${name}`, Buffer.from(data, 'base64'), { mode: 0o600 })
    }
    const script = [
      'import json, pathlib, sqlite3, sys',
      'database = pathlib.Path("/snapshot/cookies.sqlite")',
      'connection = sqlite3.connect(database)',
      'try:',
    '    rows = connection.execute("SELECT value, host, path, expiry, isSecure, isHttpOnly, sameSite FROM moz_cookies WHERE name=?", (sys.argv[1],)).fetchall()',
    '    found = any(row[0] == sys.argv[2] for row in rows)',
    '    safe_rows = [{"host": row[1], "path": row[2], "expiry": row[3], "secure": bool(row[4]), "httpOnly": bool(row[5]), "sameSite": row[6]} for row in rows[:20]]',
      '    database_check = connection.execute("PRAGMA quick_check").fetchone()[0]',
      'finally: connection.close()',
      'history = sqlite3.connect(pathlib.Path("/snapshot/places.sqlite"))',
      'try: visited = history.execute("SELECT 1 FROM moz_places WHERE url LIKE ? LIMIT 1", ("%httpbin.org/response-headers%",)).fetchone() is not None',
      'finally: history.close()',
    'print(json.dumps({"cookie": found, "visited": visited, "cookieRowsWithName": len(rows), "cookieRows": safe_rows, "databaseCheck": database_check}))',
    ].join('\n')
    const output = execFileSync('docker', [
      'run', '--rm', '--network', 'none', '--user', `${process.getuid()}:${process.getgid()}`,
      '--mount', `type=bind,source=${snapshotDir},target=/snapshot`,
      '--entrypoint', 'python3', image, '-c', script, cookieName, expectedValue,
    ], { encoding: 'utf8', timeout: 15_000 }).trim()
    return { exists: snapshot.exists, ...diagnostic, ...(JSON.parse(output) as {
      cookie: boolean
      visited: boolean
      cookieRowsWithName: number
      cookieRows: Array<{ host: string; path: string; expiry: number; secure: boolean; httpOnly: boolean; sameSite: number }>
      databaseCheck: string
    }) }
  } finally {
    rmSync(snapshotDir, { recursive: true, force: true })
  }
}

function inspectPrivateProfile(browserId: string, sessionId: string, cookieName: string, expectedValue: string): { exists: boolean; cookie: boolean } {
  if (!activeDisposableBrowserId || browserId !== activeDisposableBrowserId) {
    throw new Error('refusing private-profile inspection outside the validated disposable browser container')
  }
  if (!/^[a-f0-9]{32}$/.test(sessionId)) throw new Error('worker returned an invalid private session ID')
  const snapshotDir = mkdtempSync('/tmp/farside-private-inspect-')
  try {
    const readSnapshot = [
      'import base64, json, pathlib, sys',
      'profile = pathlib.Path("/farside-data/profiles/private") / sys.argv[1]',
      'files = {}',
      'for name in ("cookies.sqlite", "cookies.sqlite-wal", "cookies.sqlite-shm"):',
      '    path = profile / name',
      '    if path.is_file(): files[name] = base64.b64encode(path.read_bytes()).decode("ascii")',
      'print(json.dumps({"exists": profile.is_dir(), "files": files}))',
    ].join('\n')
    const snapshot = JSON.parse(execFileSync('docker', [
      'exec', browserId, 'python3', '-c', readSnapshot, sessionId,
    ], { encoding: 'utf8', timeout: 15_000, maxBuffer: 8 * 1024 * 1024 })) as {
      exists: boolean
      files: Record<string, string>
    }
    if (!snapshot.exists || !snapshot.files['cookies.sqlite']) {
      return { exists: snapshot.exists, cookie: false }
    }
    for (const [name, data] of Object.entries(snapshot.files)) {
      writeFileSync(`${snapshotDir}/${name}`, Buffer.from(data, 'base64'), { mode: 0o600 })
    }
    const query = [
      'import json, pathlib, sqlite3, sys',
      'database = pathlib.Path("/snapshot/cookies.sqlite")',
      'connection = sqlite3.connect(database)',
      'try: found = connection.execute("SELECT 1 FROM moz_cookies WHERE name=? AND value=? LIMIT 1", (sys.argv[1], sys.argv[2])).fetchone() is not None',
      'finally: connection.close()',
      'print(json.dumps({"cookie": found}))',
    ].join('\n')
    const output = execFileSync('docker', [
      'run', '--rm', '--network', 'none', '--user', `${process.getuid()}:${process.getgid()}`,
      '--mount', `type=bind,source=${snapshotDir},target=/snapshot`,
      '--entrypoint', 'python3', required('FARSIDE_TEST_BROWSER_IMAGE', browserImage),
      '-c', query, cookieName, expectedValue,
    ], { encoding: 'utf8', timeout: 15_000 }).trim()
    return { exists: snapshot.exists, ...(JSON.parse(output) as { cookie: boolean }) }
  } finally {
    rmSync(snapshotDir, { recursive: true, force: true })
  }
}

function assertDisposableTarget() {
  const project = required('FARSIDE_TEST_COMPOSE_PROJECT', composeProject)
  const store = realpathSync(resolve(required('FARSIDE_TEST_PROFILE_STORE_DIR', profileStore)))
  const runtime = new URL(process.env.FARSIDE_RUNTIME_URL ?? 'http://127.0.0.1:13000')
  if (!project.startsWith('farside-profile-e2e-')
      || !store.startsWith('/tmp/farside-profile-e2e-')
      || !['127.0.0.1', 'localhost'].includes(runtime.hostname)
      || runtime.port === '13000') {
    throw new Error('profile acceptance is restricted to its dedicated /tmp store and non-production loopback port/project')
  }

  const webIds = execFileSync('docker', [
    'ps', '-q', '--filter', `label=com.docker.compose.project=${project}`,
    '--filter', 'label=com.docker.compose.service=web',
  ], { encoding: 'utf8', timeout: 10_000 }).trim().split('\n').filter(Boolean)
  if (webIds.length !== 1) throw new Error('expected exactly one web service in the disposable Compose project')
  const web = JSON.parse(execFileSync('docker', ['inspect', webIds[0]], { encoding: 'utf8', timeout: 10_000 }))[0]
  const bindings = web.NetworkSettings?.Ports?.['8080/tcp'] as Array<{ HostIp?: string; HostPort?: string }> | null
  if (!bindings?.some((binding) => ['127.0.0.1', '::1'].includes(binding.HostIp ?? '') && binding.HostPort === runtime.port)) {
    throw new Error('runtime URL does not resolve to the declared disposable project web container')
  }
  const browserName = required('FARSIDE_TEST_BROWSER_CONTAINER', browserContainer)
  const expectedName = `${project}-browser-1`
  if (browserName !== expectedName) throw new Error(`browser container must be exactly ${expectedName}`)
  const browser = JSON.parse(execFileSync('docker', ['inspect', browserName], { encoding: 'utf8', timeout: 10_000 }))[0]
  if (browser.Config?.Labels?.['com.docker.compose.project'] !== project
      || browser.Config?.Labels?.['com.docker.compose.service'] !== 'browser'
      || browser.Config?.Image !== required('FARSIDE_TEST_BROWSER_IMAGE', browserImage)
      || !browser.Mounts?.some((mount: { Destination?: string; Source?: string; Type?: string }) =>
        mount.Destination === '/farside-data'
        && mount.Type === 'bind'
        && realpathSync(mount.Source ?? '') === store)) {
    throw new Error('refusing to inspect or operate on a browser container outside the declared disposable Compose project and profile store')
  }
  const browserId = browser.Id as string
  const storeMonitor = createProfileStoreGuard(store, browserId, {
    readFreeBytes: (path) => {
      const stats = statfsSync(path)
      return stats.bavail * stats.bsize
    },
    stopBrowser: (id) => {
      execFileSync('docker', ['stop', id], { encoding: 'utf8', timeout: 15_000 })
    },
  })
  return { project, store, runtimePort: runtime.port, browserId, storeMonitor }
}

function containerState(target: ReturnType<typeof assertDisposableTarget>): { id: string; containerId: string; pid: number; status: string; restarts: number } {
  const inspect = JSON.parse(execFileSync('docker', ['inspect', target.browserId], { encoding: 'utf8', timeout: 10_000 }))[0]
  if (inspect.Config?.Labels?.['com.docker.compose.project'] !== target.project
      || inspect.Config?.Labels?.['com.docker.compose.service'] !== 'browser'
      || inspect.Config?.Image !== required('FARSIDE_TEST_BROWSER_IMAGE', browserImage)
      || !inspect.Mounts?.some((mount: { Destination?: string; Source?: string; Type?: string }) =>
        mount.Destination === '/farside-data'
        && mount.Type === 'bind'
        && realpathSync(mount.Source ?? '') === target.store)) {
    throw new Error('refusing to operate on a browser container outside the declared disposable Compose project and profile store')
  }
  return {
    id: target.browserId,
    containerId: inspect.Id as string,
    pid: inspect.State.Pid as number,
    status: inspect.State.Status as string,
    restarts: inspect.RestartCount as number,
  }
}

function crashDisposableBrowser(target: ReturnType<typeof assertDisposableTarget>, pid: number, containerId: string) {
  if (!Number.isInteger(pid) || pid <= 1) throw new Error('validated disposable browser has no safe host PID to signal')
  if (!/^[a-f0-9]{64}$/.test(containerId)) throw new Error('validated disposable browser has no safe container identity')
  const image = required('FARSIDE_TEST_BROWSER_IMAGE', browserImage)
  const signalTarget = [
    'import os, pathlib, signal, sys',
    'pid, container_id = int(sys.argv[1]), sys.argv[2]',
    'if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"): raise SystemExit("pidfd signaling is unavailable")',
    'proc = pathlib.Path("/proc") / str(pid)',
    'def identity():',
    '    cgroups = (proc / "cgroup").read_text()',
    '    comm = (proc / "comm").read_text().strip()',
    '    if container_id not in cgroups or comm != "s6-svscan": raise SystemExit("target is not init of the exact disposable browser container")',
    '    return cgroups, comm',
    'before = identity()',
    'fd = os.pidfd_open(pid, 0)',
    'try:',
    '    if identity() != before: raise SystemExit("target process identity changed during pidfd acquisition")',
    '    signal.pidfd_send_signal(fd, signal.SIGKILL)',
    'finally: os.close(fd)',
  ].join('\n')
  const name = `${target.project}-host-crash-helper`
  const labels = [
    `--label=com.farside.smoke.project=${target.project}`,
    `--label=com.docker.compose.project=${target.project}`,
    '--label=com.docker.compose.service=host-crash-helper',
  ]
  let operationError: unknown
  try {
    execFileSync('docker', [
      'run', '--detach', '--name', name, ...labels,
      '--pid=host', '--network=none', '--cap-drop=ALL', '--cap-add=KILL',
      '--security-opt', 'no-new-privileges', '--entrypoint', 'python3', image,
      '-c', signalTarget, String(pid), containerId,
    ], { encoding: 'utf8', timeout: 15_000 })
    const exited = execFileSync('docker', ['wait', name], { encoding: 'utf8', timeout: 15_000 }).trim()
    if (exited !== '0') throw new Error(`host-signal helper exited ${exited}`)
  } catch (error) {
    operationError = error
  }
  let cleanupError: Error | undefined
  try {
    const removed = spawnSync('docker', ['rm', '--force', name], { encoding: 'utf8', timeout: 15_000 })
    const verified = spawnSync('docker', ['inspect', name], { encoding: 'utf8', timeout: 10_000 })
    const output = `${verified.stderr ?? ''}\n${removed.stderr ?? ''}`.toLowerCase()
    if (verified.error || removed.error || verified.status === null || removed.status === null
      || verified.status === 0
      || (!output.includes('no such object') && !output.includes('no such container'))
      || (removed.status !== 0 && !output.includes('no such container') && !output.includes('no such object'))) {
      cleanupError = new Error(`could not confirm host-signal helper cleanup: ${output}`)
    }
  } catch (error) {
    cleanupError = new Error(`could not confirm host-signal helper cleanup: ${String(error)}`)
  }
  if (cleanupError) throw cleanupError
  if (operationError) throw operationError
}

async function signIn(page: Page, username: string, password: string) {
  await page.goto('/')
  await expect(page.getByTestId('runtime-login')).toBeVisible()
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

async function startSession(page: Page, assertHeadroom: () => void, mode: 'persistent' | 'private' = 'persistent') {
  assertHeadroom()
  await expect(page.getByTestId('runtime-session-start')).toBeVisible({ timeout: 30_000 })
  await page.getByLabel('Profile mode').selectOption(mode)
  let streamConnected = false
  const videoFrameTags: number[] = []
  page.on('websocket', (socket) => {
    if (!new URL(socket.url()).pathname.endsWith('/engine/api/websockets')) return
    streamConnected = true
    socket.on('framereceived', (frame) => {
      if (typeof frame.payload !== 'string' && frame.payload.byteLength) {
        videoFrameTags.push(new Uint8Array(frame.payload)[0])
      }
    })
  })
  await page.getByRole('button', { name: 'Start Firefox' }).click()
  await expect.poll(async () => {
    assertHeadroom()
    if (await page.getByTestId('runtime-browser').isVisible()) return 'ready'
    const alert = page.getByRole('alert')
    return await alert.isVisible() ? `rejected: ${await alert.innerText()}` : 'starting'
  }, { timeout: 90_000 }).toBe('ready')
  await expect.poll(() => { assertHeadroom(); return streamConnected }, { timeout: 60_000 }).toBe(true)
  await expect.poll(() => { assertHeadroom(); return videoFrameTags.includes(4) }, { timeout: 60_000 }).toBe(true)
  const video = page.frameLocator('[data-testid="engine-frame"]').locator('video').first()
  await expect.poll(async () => {
    assertHeadroom()
    return video.evaluate((element: HTMLVideoElement) => element.readyState >= 2 && element.videoWidth > 0)
  }, { timeout: 60_000 }).toBe(true)
  const firstVideoTime = await video.evaluate((element: HTMLVideoElement) => element.currentTime)
  await expect.poll(async () => {
    assertHeadroom()
    return video.evaluate((element: HTMLVideoElement) => element.currentTime)
  }, { timeout: 10_000 }).toBeGreaterThan(firstVideoTime + 0.5)
}

async function navigateToCookieResponse(page: Page, assertHeadroom: () => void, name: string, value: string) {
  assertHeadroom()
  const persistentCookie = encodeURIComponent(`${name}=${value}; Max-Age=86400; Path=/`)
  const address = `https://httpbin.org/response-headers?Set-Cookie=${persistentCookie}`
  // Exercise the production authenticated navigation control. Stream keyboard
  // input has its own live-stream acceptance test; coordinate-based entry here
  // was flaky and could leave Firefox on a blank new tab while packet checks passed.
  await page.getByLabel('Website or search').fill(address)
  await page.getByRole('button', { name: 'Go' }).click()
  await waitWithProfileStoreHeadroom(page, assertHeadroom, 15_000)
}

async function expectSignedLibrary(page: Page, ownMarker: string, bookmarkMarker: string, otherMarker?: string) {
  await expect.poll(async () => {
    const response = await page.request.get('/api/v1/sessions/current/tabs')
    if (!response.ok()) return null
    const snapshot = await response.json() as {
      fresh: boolean
      historyFresh: boolean
      bookmarksFresh: boolean
      tabs: { active: boolean; url: string }[]
      history: { url: string }[]
      bookmarks: { url: string }[]
    }
    return {
      fresh: snapshot.fresh && snapshot.historyFresh && snapshot.bookmarksFresh,
      activeTab: snapshot.tabs.some((tab) => tab.active && tab.url.includes(ownMarker)),
      ownVisit: snapshot.history.some((visit) => visit.url.includes(ownMarker)),
      otherVisit: otherMarker ? snapshot.history.some((visit) => visit.url.includes(otherMarker)) : false,
      bookmarked: snapshot.bookmarks.some((bookmark) => bookmark.url.includes(bookmarkMarker)),
    }
  }, { timeout: 40_000 }).toEqual({
    fresh: true, activeTab: true, ownVisit: true, otherVisit: false, bookmarked: !otherMarker,
  })
}

async function bookmarkActivePage(page: Page) {
  await page.getByText('Tabs & library', { exact: true }).click()
  await page.getByRole('button', { name: 'Bookmark page', exact: true }).click()
}

test('separates persistent Firefox cookies and purges private data after browser crash', async ({ browser }) => {
  test.setTimeout(360_000)
  required('FARSIDE_TEST_PROFILE_STORE_DIR', profileStore)
  required('FARSIDE_TEST_BROWSER_CONTAINER', browserContainer)
  required('FARSIDE_TEST_COMPOSE_PROJECT', composeProject)
  required('FARSIDE_TEST_BROWSER_IMAGE', browserImage)
  const target = assertDisposableTarget()
  if (!firstPassword || !secondPassword || firstUser.toLowerCase() === secondUser.toLowerCase()) {
    throw new Error('two distinct synthetic users and passwords are required')
  }
  const storeMonitor = target.storeMonitor
  activeProfileStoreMonitor = storeMonitor
  activeDisposableBrowserId = target.browserId
  const assertHeadroom = storeMonitor.check
  const signedTabs = process.env.FARSIDE_TEST_SIGNED_TABS === '1'

  const marker = randomBytes(12).toString('hex')
  if (/[^ -~]/.test(firstUser + secondUser)) {
    throw new Error('synthetic profile test usernames must be ASCII to match browser-facing UI input')
  }
  const firstCookie = `farsideuserone${marker}`
  const secondCookie = `farsideusertwo${marker}`
  const firstReopenCookie = `farsideuseronereopen${marker}`
  const secondReopenCookie = `farsideusertworeopen${marker}`
  const privateCookie = `farsideprivate${marker}`

  const first = await browser.newPage({ serviceWorkers: 'block' })
  await signIn(first, firstUser, firstPassword)
  await startSession(first, assertHeadroom)
  await navigateToCookieResponse(first, assertHeadroom, firstCookie, marker)
  if (signedTabs) {
    await bookmarkActivePage(first)
    await expectSignedLibrary(first, firstCookie, firstCookie)
  }
  await first.getByRole('button', { name: 'End session' }).click()
  await expect(first.getByTestId('runtime-session-start')).toBeVisible({ timeout: 45_000 })
  const firstProfile = inspectProfile(target.browserId, firstUser, firstCookie, marker)
  expect(firstProfile, `First user's persistent profile inspection: ${JSON.stringify(firstProfile)}`).toMatchObject({ exists: true, cookie: true, visited: true })
  await first.getByRole('button', { name: 'Sign out' }).click()

  const second = await browser.newPage({ serviceWorkers: 'block' })
  await signIn(second, secondUser, secondPassword)
  await startSession(second, assertHeadroom)
  await navigateToCookieResponse(second, assertHeadroom, secondCookie, marker)
  if (signedTabs) await expectSignedLibrary(second, secondCookie, firstCookie, firstCookie)
  await second.getByRole('button', { name: 'End session' }).click()
  await expect(second.getByTestId('runtime-session-start')).toBeVisible({ timeout: 45_000 })
  const secondProfile = inspectProfile(target.browserId, secondUser, secondCookie, marker)
  expect(secondProfile, `Second user's persistent profile inspection: ${JSON.stringify(secondProfile)}`).toMatchObject({ exists: true, cookie: true, visited: true })
  expect(inspectProfile(target.browserId, secondUser, firstCookie, marker).cookie).toBe(false)
  expect(inspectProfile(target.browserId, firstUser, secondCookie, marker).cookie).toBe(false)
  expect(inspectProfile(target.browserId, firstUser, firstCookie, marker).cookie).toBe(true)
  await second.getByRole('button', { name: 'Sign out' }).click()

  await signIn(first, firstUser, firstPassword)
  await startSession(first, assertHeadroom)
  await navigateToCookieResponse(first, assertHeadroom, firstReopenCookie, marker)
  if (signedTabs) await expectSignedLibrary(first, firstReopenCookie, firstCookie)
  await first.getByRole('button', { name: 'End session' }).click()
  await expect(first.getByTestId('runtime-session-start')).toBeVisible({ timeout: 45_000 })
  const firstReopenedProfile = inspectProfile(target.browserId, firstUser, firstReopenCookie, marker)
  expect(firstReopenedProfile, `First user's reopened persistent profile inspection: ${JSON.stringify(firstReopenedProfile)}`).toMatchObject({ exists: true, cookie: true, visited: true })
  expect(inspectProfile(target.browserId, firstUser, firstCookie, marker).cookie).toBe(true)
  await first.getByRole('button', { name: 'Sign out' }).click()

  await signIn(second, secondUser, secondPassword)
  await startSession(second, assertHeadroom)
  await navigateToCookieResponse(second, assertHeadroom, secondReopenCookie, marker)
  await second.getByRole('button', { name: 'End session' }).click()
  await expect(second.getByTestId('runtime-session-start')).toBeVisible({ timeout: 45_000 })
  const secondReopenedProfile = inspectProfile(target.browserId, secondUser, secondReopenCookie, marker)
  expect(secondReopenedProfile, `Second user's reopened persistent profile inspection: ${JSON.stringify(secondReopenedProfile)}`).toMatchObject({ exists: true, cookie: true, visited: true })
  expect(inspectProfile(target.browserId, secondUser, secondCookie, marker).cookie).toBe(true)
  await second.getByRole('button', { name: 'Sign out' }).click()

  await signIn(second, secondUser, secondPassword)
  await startSession(second, assertHeadroom, 'private')
  const currentResponse = await second.request.get('/api/v1/sessions/current')
  expect(currentResponse.ok()).toBe(true)
  const current = (await currentResponse.json()).session as { id: string; mode: string }
  expect(current.mode).toBe('private')
  await navigateToCookieResponse(second, assertHeadroom, privateCookie, marker)
  if (signedTabs) {
    const response = await second.request.get('/api/v1/sessions/current/tabs')
    expect(response.ok()).toBe(true)
    expect(await response.json()).toMatchObject({ librarySuppressed: true, history: [], bookmarks: [] })
  }
  expect(inspectPrivateProfile(target.browserId, current.id, privateCookie, marker)).toEqual({ exists: true, cookie: true })

  const before = containerState(target)
  assertHeadroom()
  if (before.status !== 'running') throw new Error('declared browser container is not running')
  // Kill PID 1 from inside the disposable container to model a process crash.
  // `docker kill` is treated as an intentional manual stop by Docker and can
  // suppress the configured restart policy, so it cannot verify crash recovery.
  crashDisposableBrowser(target, before.pid, before.containerId)
  await expect.poll(() => containerState(target).restarts, { timeout: 60_000 }).toBeGreaterThan(before.restarts)
  await expect.poll(() => containerState(target).status, { timeout: 60_000 }).toBe('running')
  await expect.poll(async () => {
    const response = await second.request.get('/api/v1/sessions/current')
    if (!response.ok()) return 'recovering'
    return ((await response.json()).session ?? null) === null ? 'cleared' : 'active'
  }, { timeout: 60_000 }).toBe('cleared')
  expect(inspectPrivateProfile(target.browserId, current.id, privateCookie, marker)).toEqual({ exists: false, cookie: false })
  expect(inspectProfile(target.browserId, firstUser, firstCookie, marker).cookie).toBe(true)
  expect(inspectProfile(target.browserId, secondUser, secondCookie, marker).cookie).toBe(true)
  expect(inspectProfile(target.browserId, firstUser, privateCookie, marker).cookie).toBe(false)
  expect(inspectProfile(target.browserId, secondUser, privateCookie, marker).cookie).toBe(false)
  await second.getByRole('button', { name: 'Sign out' }).click()
  await first.close()
  await second.close()
})
