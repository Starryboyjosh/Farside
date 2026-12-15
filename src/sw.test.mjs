/* global Request, Response, URL, console */

import { describe, expect, it } from 'vitest'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const sourceUrl = new URL('../public/sw.js', import.meta.url)
const source = await readFile(sourceUrl, 'utf8')

function loadServiceWorker() {
  const listeners = new Map()
  const cacheCalls = []
  const cache = {
    addAll: async () => {},
    match: async (request) => { cacheCalls.push(['match', request]); return undefined },
    put: async (request) => { cacheCalls.push(['put', request]) },
  }
  const context = {
    URL,
    console,
    fetch: async () => new Response('network'),
    caches: {
      keys: async () => [],
      open: async (name) => { cacheCalls.push(['open', name]); return cache },
      delete: async () => true,
    },
    self: {
      location: { origin: 'https://farside.test' },
      clients: { claim: async () => {} },
      addEventListener: (name, handler) => listeners.set(name, handler),
      skipWaiting: async () => {},
    },
  }
  vm.runInNewContext(source, context, { filename: sourceUrl.pathname })
  return { listeners, cacheCalls }
}

describe('Farside service worker privacy boundary', () => {
  it.each([
    'https://farside.test/api/v1/sessions/current/tabs',
    'https://farside.test/engine/#token=stream-secret',
  ])('does not intercept or cache %s', (url) => {
    const { listeners, cacheCalls } = loadServiceWorker()
    let intercepted = false
    listeners.get('fetch')({
      request: new Request(url),
      respondWith: () => { intercepted = true },
    })

    expect(intercepted).toBe(false)
    expect(cacheCalls).toEqual([])
  })

  it('keeps same-origin static assets on the app-shell cache path', () => {
    const { listeners, cacheCalls } = loadServiceWorker()
    let intercepted = false
    listeners.get('fetch')({
      request: new Request('https://farside.test/assets/app.js'),
      respondWith: () => { intercepted = true },
    })

    expect(intercepted).toBe(true)
    expect(cacheCalls[0]).toEqual(['open', 'farside-app-shell-v1'])
  })

  it('keeps this test outside Vite public assets', async () => {
    await expect(readFile(new URL('../public/sw.test.mjs', import.meta.url), 'utf8'))
      .rejects.toMatchObject({ code: 'ENOENT' })
  })
})
