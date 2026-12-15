import { createRoot } from 'react-dom/client'
import './styles.css'
import { RuntimeBrowser } from './RuntimeBrowser'

const root = createRoot(document.getElementById('root')!)

if (import.meta.env.DEV) {
  void import('./App').then(({ default: App }) => root.render(<App />))
} else if (import.meta.env.VITE_FARSIDE_RUNTIME_ENABLED === 'true') {
  root.render(<RuntimeBrowser />)
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      void navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => undefined)
    }, { once: true })
  }
} else {
  root.render(<main className="unavailable" data-testid="production-unavailable"><span className="brand-mark" aria-hidden="true">f</span><p className="eyebrow">Farside</p><h1>Browser session unavailable</h1><p>The browser service has not been configured. No demo session is included in this build.</p><p className="unavailable-note">The app shell may be available offline. No browser engine, remote session, or account service is connected.</p></main>)
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      void navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => undefined)
    }, { once: true })
  }
}
