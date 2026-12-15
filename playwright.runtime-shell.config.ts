import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/runtime_shell.e2e.ts',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: 'line',
  use: {
    ...devices['iPhone 13'],
    viewport: { width: 320, height: 700 },
    isMobile: true,
    hasTouch: true,
    baseURL: 'http://127.0.0.1:4175',
    browserName: 'chromium',
  },
  webServer: {
    command: 'VITE_FARSIDE_RUNTIME_ENABLED=true npm run build && npm run preview -- --host 127.0.0.1 --port 4175',
    url: 'http://127.0.0.1:4175',
    reuseExistingServer: false,
    timeout: 120_000,
  },
})
