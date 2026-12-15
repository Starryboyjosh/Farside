const CACHE_PREFIX = 'farside-app-shell-'
const CACHE_NAME = `${CACHE_PREFIX}v1`
const APP_SHELL_PATHS = [
  '/',
  '/index.html',
  '/offline.html',
  '/sw.js',
  '/manifest.webmanifest',
  '/icons/farside.svg',
  '/icons/apple-touch-icon.png',
  '/icons/farside-192.png',
  '/icons/farside-512.png',
  '/icons/farside-192.svg',
  '/icons/farside-512.svg',
]

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const response = await fetch('/')
    const html = await response.clone().text()
    const referencedAssets = [...html.matchAll(/(?:src|href)=["']([^"']+)["']/g)]
      .map((match) => new URL(match[1], self.location.origin))
      .filter((url) => url.origin === self.location.origin && url.pathname.startsWith('/assets/') && /\.(?:css|js)$/.test(url.pathname))
      .map((url) => url.pathname)
    const cache = await caches.open(CACHE_NAME)
    await cache.addAll([...new Set([...APP_SHELL_PATHS, ...referencedAssets])])
    await self.skipWaiting()
  })())
})

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys()
    await Promise.all(names.filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME).map((name) => caches.delete(name)))
    await self.clients.claim()
  })())
})

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return

  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/engine/')) return

  if (request.mode === 'navigate' && (url.pathname === '/' || url.pathname === '/index.html')) {
    event.respondWith((async () => {
      try {
        return await fetch(request)
      } catch {
        const cache = await caches.open(CACHE_NAME)
        return (await cache.match('/offline.html')) || (await cache.match('/')) || (await cache.match('/index.html')) || Response.error()
      }
    })())
    return
  }

  event.respondWith((async () => {
    const cache = await caches.open(CACHE_NAME)
    const cached = await cache.match(request)
    return cached || fetch(request)
  })())
})
