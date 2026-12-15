import { defineConfig, devices } from '@playwright/test'

/**
 * The demo suite deliberately runs against a local Vite server. The app is a
 * fixture-only browser shell, so the suite must not depend on a remote origin.
 * Responsive projects keep the narrow layout contract visible in CI instead
 * of relying on a single desktop viewport.
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.e2e.ts',
  testIgnore: [
    '**/production.e2e.ts',
    '**/runtime.e2e.ts',
    '**/runtime_profiles.e2e.ts',
    '**/runtime_shell.e2e.ts',
  ],
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: 'line',
  use: {
    baseURL: 'http://127.0.0.1:5174',
    trace: 'retain-on-failure',
  },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 5174',
    url: 'http://127.0.0.1:5174',
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
  projects: [
    {
      name: 'desktop-chromium',
      use: { ...devices['Desktop Chrome'], browserName: 'chromium' },
    },
    {
      name: 'phone-portrait',
      use: { ...devices['iPhone 13'], browserName: 'chromium' },
    },
    {
      name: 'phone-landscape',
      use: { ...devices['iPhone 13 landscape'], browserName: 'chromium' },
    },
    {
      name: 'phone-landscape-tight',
      use: {
        ...devices['iPhone 13 landscape'],
        browserName: 'chromium',
        viewport: { width: 750, height: 342 },
        isMobile: true,
        hasTouch: true,
      },
    },
    {
      name: 'tablet',
      use: { ...devices['iPad Mini'], browserName: 'chromium' },
    },
    {
      name: 'narrow-320',
      use: {
        ...devices['Desktop Chrome'],
        browserName: 'chromium',
        viewport: { width: 320, height: 568 },
        isMobile: true,
        hasTouch: true,
      },
    },
  ],
})
