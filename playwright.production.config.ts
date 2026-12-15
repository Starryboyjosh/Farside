import { defineConfig, devices } from '@playwright/test'

/**
 * Production-only smoke checks. Build first with `npm run production:e2e`;
 * the preview server then serves the generated fail-closed shell locally.
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: '**/production.e2e.ts',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: 'line',
  use: {
    baseURL: 'http://127.0.0.1:4174',
    trace: 'retain-on-failure',
    ...devices['Desktop Chrome'],
    browserName: 'chromium',
  },
  webServer: {
    command: 'npm run preview -- --host 127.0.0.1 --port 4174',
    url: 'http://127.0.0.1:4174',
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
})
