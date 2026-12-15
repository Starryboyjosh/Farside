import { expect, test } from '@playwright/test'

test.describe('Farside production shell', () => {
  test('fails closed without demo fixtures or remote integrations', async ({ page, request }) => {
    await page.goto('/')
    await expect(page.getByTestId('production-unavailable')).toBeVisible()
    await expect(page.getByText(/unavailable|not connected|service/i).first()).toBeVisible()
    await expect(page.locator('body')).not.toContainText('docs.farside.test')
    await expect(page.locator('body')).not.toContainText('media.farside.test')
    await expect(page.locator('body')).not.toContainText('status.farside.test')

    const resourceUrls = await page.evaluate(() => performance.getEntriesByType('resource').map((entry) => entry.name))
    const networkUrls = resourceUrls.filter((url) => /^https?:/i.test(url))
    const appOrigin = new URL(page.url()).origin
    expect(networkUrls.every((url) => new URL(url).origin === appOrigin)).toBe(true)

    const scriptUrls = await page.locator('script[src]').evaluateAll((scripts) => scripts.map((script) => (script as HTMLScriptElement).src))
    for (const scriptUrl of scriptUrls) {
      const scriptResponse = await request.get(scriptUrl)
      expect(scriptResponse.ok()).toBe(true)
      const scriptText = await scriptResponse.text()
      expect(scriptText).not.toMatch(/docs\.farside\.test|media\.farside\.test|status\.farside\.test|DemoBrowserAdapter|BROWSER_PROFILES/)
    }
  })

  test('serves third-party notices for the production bundle', async ({ request }) => {
    const response = await request.get('/third-party-licenses.txt')
    expect(response.ok()).toBe(true)
    expect(response.headers()['content-type']).toContain('text/plain')
    const notices = await response.text()
    expect(notices).toMatch(/^## react - \S+ \(MIT\)$/m)
    expect(notices).toMatch(/^## react-dom - \S+ \(MIT\)$/m)
    expect(notices).toMatch(/^## scheduler - \S+ \(MIT\)$/m)
    expect(notices).toContain('Permission is hereby granted, free of charge')
  })

  test('serves a valid installable manifest', async ({ request }) => {
    const response = await request.get('/manifest.webmanifest')
    expect(response.ok()).toBe(true)
    const manifest = await response.json() as {
      name?: string
      short_name?: string
      start_url?: string
      display?: string
      icons?: Array<{ src?: string; sizes?: string }>
    }
    expect(manifest.name ?? manifest.short_name).toMatch(/farside/i)
    expect(manifest.start_url).toBeTruthy()
    expect(manifest.display).toMatch(/standalone|minimal-ui/i)
    expect(manifest.icons?.length).toBeGreaterThan(0)
    for (const icon of manifest.icons ?? []) {
      expect(icon.src).toBeTruthy()
      const iconResponse = await request.get(new URL(icon.src ?? '', 'http://127.0.0.1:4174').toString())
      expect(iconResponse.ok()).toBe(true)
    }
  })

  test('registers an app-shell worker with same-origin, fixture-free cache entries', async ({ page }) => {
    await page.goto('/')
    await page.waitForFunction(() => 'serviceWorker' in navigator)
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready
    })

    const workerAndCache = await page.evaluate(async () => {
      const registrations = await navigator.serviceWorker.getRegistrations()
      const cacheNames = await caches.keys()
      const cacheEntries = await Promise.all(cacheNames.map(async (name) => ({
        name,
        urls: (await (await caches.open(name)).keys()).map((request) => request.url),
      })))
      return {
        registrations: registrations.map((registration) => registration.active?.scriptURL ?? registration.scope),
        cacheNames,
        cacheEntries,
      }
    })

    expect(workerAndCache.registrations.length).toBeGreaterThan(0)
    expect(workerAndCache.registrations.every((url) => new URL(url).origin === 'http://127.0.0.1:4174')).toBe(true)
    expect(workerAndCache.cacheNames.length).toBeGreaterThan(0)
    for (const entry of workerAndCache.cacheEntries) {
      expect(entry.urls.length).toBeGreaterThan(0)
      expect(entry.urls.every((url) => new URL(url).origin === 'http://127.0.0.1:4174')).toBe(true)
      expect(entry.urls.join('\n')).not.toMatch(/docs\.farside\.test|media\.farside\.test|status\.farside\.test|fixture/i)
    }
  })

  test('keeps the unavailable shell visible after an offline reload', async ({ page, context }) => {
    await page.goto('/')
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready
    })
    await page.reload()
    await page.waitForFunction(() => navigator.serviceWorker.controller !== null)
    await expect(page.getByTestId('production-unavailable')).toBeVisible()
    await context.setOffline(true)
    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect(page.getByTestId('production-unavailable')).toBeVisible()
    await expect(page.getByText(/unavailable|offline|not connected/i).first()).toBeVisible()
  })
})
